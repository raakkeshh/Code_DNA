import React, { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Check,
  FolderGit2,
  Loader2,
  MoreHorizontal,
  RefreshCw,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import { StatusBadge, toneForSeverity } from '../components/StatusBadge';
import { useWorkspace } from '../context/WorkspaceContext';
import type { RepositoryRecord } from '../types/api';
import {
  formatRelativeOrShortDate,
  humanizeRepoStatus,
  humanizeStageName,
  USER_PIPELINE_STEPS,
} from '../utils/stageLabels';

const MAX_ZIP_BYTES = 20 * 1024 * 1024;

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function RepositoriesPage() {
  const {
    repositories,
    activeRepoId,
    activeJob,
    loadingRepos,
    jobError,
    setActiveRepoId,
    refreshRepositories,
    trackJob,
    clearImpactCacheForRepo,
  } = useWorkspace();
  const navigate = useNavigate();

  const [sourceTab, setSourceTab] = useState<'github' | 'upload'>('github');
  const [githubUrl, setGithubUrl] = useState('');
  const [archiveFile, setArchiveFile] = useState<File | null>(null);
  const [archiveName, setArchiveName] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [feedback, setFeedback] = useState<{ tone: 'error' | 'success'; text: string } | null>(null);
  const [openMenuId, setOpenMenuId] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<RepositoryRecord | null>(null);
  const [autoOpenRepoId, setAutoOpenRepoId] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!autoOpenRepoId || !activeJob || activeJob.repo_id !== autoOpenRepoId) return;
    if (activeJob.status === 'completed') {
      setAutoOpenRepoId(null);
      setActiveRepoId(activeJob.repo_id);
      void refreshRepositories().then(() => {
        navigate('/');
      });
    } else if (activeJob.status === 'failed') {
      setAutoOpenRepoId(null);
      setFeedback({
        tone: 'error',
        text: activeJob.error || 'Repository analysis could not be completed.',
      });
    }
  }, [activeJob, autoOpenRepoId, setActiveRepoId, refreshRepositories, navigate]);

  const handleSelectZip = (file: File | null) => {
    setFeedback(null);
    if (!file) {
      setArchiveFile(null);
      if (fileInputRef.current) fileInputRef.current.value = '';
      return;
    }
    if (!file.name.toLowerCase().endsWith('.zip')) {
      setArchiveFile(null);
      if (fileInputRef.current) fileInputRef.current.value = '';
      setFeedback({
        tone: 'error',
        text: 'Only ZIP archives (.zip) are supported. Compress your project into a .zip file before uploading.',
      });
      return;
    }
    if (file.size === 0) {
      setArchiveFile(null);
      if (fileInputRef.current) fileInputRef.current.value = '';
      setFeedback({ tone: 'error', text: 'Selected ZIP file is empty.' });
      return;
    }
    if (file.size > MAX_ZIP_BYTES) {
      setArchiveFile(null);
      if (fileInputRef.current) fileInputRef.current.value = '';
      setFeedback({ tone: 'error', text: 'Selected ZIP exceeds the 20 MB upload size limit.' });
      return;
    }
    setArchiveFile(file);
  };

  const handleGitHubSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!githubUrl.trim()) return;
    setSubmitting(true);
    setFeedback(null);
    try {
      const res = await apiClient.registerGitHub(githubUrl.trim(), true);
      setActiveRepoId(res.repository.repo_id);
      setAutoOpenRepoId(res.repository.repo_id);
      trackJob(res.job);
      setGithubUrl('');
      await refreshRepositories();
    } catch (err) {
      setFeedback({
        tone: 'error',
        text: err instanceof Error ? err.message : 'Unable to register repository URL.',
      });
    } finally {
      setSubmitting(false);
    }
  };

  const handleUploadSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!archiveFile) return;
    setSubmitting(true);
    setFeedback(null);
    try {
      const res = await apiClient.uploadArchive(archiveFile, archiveName, true);
      setActiveRepoId(res.repository.repo_id);
      setAutoOpenRepoId(res.repository.repo_id);
      trackJob(res.job);
      setArchiveFile(null);
      setArchiveName('');
      if (fileInputRef.current) fileInputRef.current.value = '';
      await refreshRepositories();
    } catch (err) {
      setFeedback({
        tone: 'error',
        text: err instanceof Error ? err.message : 'Unable to upload ZIP archive.',
      });
    } finally {
      setSubmitting(false);
    }
  };

  const handleLoadSample = async () => {
    setSubmitting(true);
    setFeedback(null);
    try {
      const res = await apiClient.loadSampleRepository('impact_project');
      setActiveRepoId(res.repository.repo_id);
      setAutoOpenRepoId(res.repository.repo_id);
      trackJob(res.job);
      await refreshRepositories();
    } catch (err) {
      setFeedback({
        tone: 'error',
        text: err instanceof Error ? err.message : 'Unable to load sample project.',
      });
    } finally {
      setSubmitting(false);
    }
  };

  const handleOpenProject = (repoId: string) => {
    setActiveRepoId(repoId);
    navigate('/');
  };

  const handleReanalyze = async (repoId: string) => {
    setOpenMenuId(null);
    setFeedback(null);
    clearImpactCacheForRepo(repoId);
    try {
      const job = await apiClient.triggerAnalysis(repoId, true);
      trackJob(job);
      await refreshRepositories();
    } catch (err) {
      setFeedback({
        tone: 'error',
        text: err instanceof Error ? err.message : 'Unable to start reanalysis.',
      });
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget || deleting) return;
    const targetId = deleteTarget.repo_id;
    const targetName = deleteTarget.name;
    setDeleting(true);
    try {
      await apiClient.deleteRepository(targetId);
      clearImpactCacheForRepo(targetId);
      setDeleteTarget(null);
      await refreshRepositories();
      setFeedback({ tone: 'success', text: `Deleted project '${targetName}'.` });
    } catch (err) {
      setDeleteTarget(null);
      setFeedback({
        tone: 'error',
        text: err instanceof Error ? err.message : 'Unable to delete project.',
      });
    } finally {
      setDeleting(false);
    }
  };

  const activeStageLabel = activeJob ? humanizeStageName(activeJob.current_stage) : '';
  const activeStepIdx = USER_PIPELINE_STEPS.findIndex((s) => s.label === activeStageLabel);

  return (
    <div className="space-y-8">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-ink">Projects</h1>
          <p className="mt-1 text-sm text-muted">
            Add a Python repository to analyze or open an existing project.
          </p>
        </div>

        <button
          type="button"
          disabled={submitting}
          onClick={handleLoadSample}
          className="rounded-md border border-border bg-surface px-3.5 py-2 text-xs font-medium text-ink transition-colors hover:bg-subtle disabled:opacity-50"
        >
          Try sample project
        </button>
      </div>

      {/* Add Project */}
      <section className="rounded-lg border border-border bg-surface p-5">
        <div className="mb-4 flex gap-4 border-b border-border pb-3 text-xs font-medium">
          <button
            type="button"
            onClick={() => {
              setFeedback(null);
              setSourceTab('github');
            }}
            className={`inline-flex items-center gap-1.5 pb-1 transition-colors ${
              sourceTab === 'github'
                ? 'border-b-2 border-accent font-semibold text-ink'
                : 'text-muted hover:text-ink'
            }`}
          >
            <FolderGit2 className="h-3.5 w-3.5" />
            <span>GitHub Repository</span>
          </button>
          <button
            type="button"
            onClick={() => {
              setFeedback(null);
              setSourceTab('upload');
            }}
            className={`inline-flex items-center gap-1.5 pb-1 transition-colors ${
              sourceTab === 'upload'
                ? 'border-b-2 border-accent font-semibold text-ink'
                : 'text-muted hover:text-ink'
            }`}
          >
            <Upload className="h-3.5 w-3.5" />
            <span>Upload Archive</span>
          </button>
        </div>

        {sourceTab === 'github' ? (
          <form onSubmit={handleGitHubSubmit} className="flex flex-col gap-2.5 sm:flex-row">
            <input
              type="url"
              value={githubUrl}
              onChange={(e) => setGithubUrl(e.target.value)}
              placeholder="https://github.com/owner/repository"
              className="flex-1 rounded-md border border-border bg-canvas px-3.5 py-2 text-sm text-ink focus:border-accent focus:outline-none"
              required
            />
            <button
              type="submit"
              disabled={submitting}
              className="rounded-md border border-accent bg-accent px-5 py-2 text-sm font-medium text-white transition-colors hover:bg-accent-hover disabled:opacity-50"
            >
              {submitting ? 'Starting...' : 'Analyze Repository'}
            </button>
          </form>
        ) : (
          <form onSubmit={handleUploadSubmit} className="space-y-3">
            <div className="flex flex-col gap-2.5 sm:flex-row sm:items-center">
              <input
                ref={fileInputRef}
                aria-label="Select .zip repository archive"
                type="file"
                accept=".zip,application/zip"
                onChange={(e) => handleSelectZip(e.target.files?.[0] || null)}
                className="flex-1 text-xs text-muted file:mr-3 file:rounded-md file:border file:border-border file:bg-canvas file:px-3 file:py-2 file:text-xs file:font-medium file:text-ink hover:file:bg-subtle"
              />
              <input
                type="text"
                value={archiveName}
                onChange={(e) => setArchiveName(e.target.value)}
                placeholder="Optional project name"
                className="w-full rounded-md border border-border bg-canvas px-3 py-2 text-sm text-ink focus:border-accent focus:outline-none sm:w-48"
              />
              <button
                type="submit"
                disabled={submitting || !archiveFile}
                className="rounded-md border border-accent bg-accent px-5 py-2 text-sm font-medium text-white transition-colors hover:bg-accent-hover disabled:opacity-50"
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
                  onClick={() => handleSelectZip(null)}
                  aria-label="Remove selected ZIP file"
                  className="ml-2 inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-muted hover:text-ink"
                >
                  <X className="h-3.5 w-3.5" />
                  <span>Remove</span>
                </button>
              </div>
            )}

            <p className="text-xs text-muted">
              Only ZIP archives are supported. Compress your project into a .zip file before uploading. Individual files and other archive formats are not accepted.
            </p>
          </form>
        )}
      </section>

      {feedback && (
        <div
          className={`rounded-md border px-4 py-3 text-xs font-medium ${
            feedback.tone === 'error'
              ? 'border-[#E8C4C1] bg-[#FBF0EF] text-danger'
              : 'border-[#BDD8CA] bg-[#EEF6F2] text-success'
          }`}
        >
          {feedback.text}
        </div>
      )}

      {!feedback && jobError && (
        <div className="rounded-md border border-[#E8C4C1] bg-[#FBF0EF] px-4 py-3 text-xs font-medium text-danger">
          {jobError}
        </div>
      )}

      {/* Single understandable progress indicator for active analysis */}
      {activeJob && (activeJob.status === 'queued' || activeJob.status === 'running') && (
        <section className="rounded-lg border border-border bg-surface p-5">
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-2 text-sm font-semibold text-ink">
              <Loader2 className="h-4 w-4 animate-spin text-accent" />
              <span>{activeStageLabel}</span>
            </div>
            <span className="text-xs font-medium tabular-nums text-muted">
              {activeJob.progress_percent}%
            </span>
          </div>
          <div className="mt-3 h-1.5 w-full overflow-hidden rounded-full bg-border">
            <div
              className="h-full bg-accent transition-all duration-300"
              style={{ width: `${Math.max(5, activeJob.progress_percent)}%` }}
            />
          </div>
          <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-5">
            {USER_PIPELINE_STEPS.map((step, idx) => {
              const done = activeStepIdx > idx;
              const current = activeStepIdx === idx;
              return (
                <div
                  key={step.key}
                  className={`flex items-center gap-1.5 text-xs ${
                    done ? 'text-success' : current ? 'font-semibold text-ink' : 'text-muted'
                  }`}
                >
                  {done ? (
                    <Check className="h-3.5 w-3.5 shrink-0" />
                  ) : (
                    <span
                      className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                        current ? 'bg-accent' : 'bg-border'
                      }`}
                    />
                  )}
                  <span className="truncate">{step.label}</span>
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* Project Library */}
      <section className="rounded-lg border border-border bg-surface">
        {loadingRepos ? (
          <p className="p-6 text-sm text-muted">Loading projects...</p>
        ) : repositories.length === 0 ? (
          <p className="p-8 text-center text-sm text-muted">
            No projects yet. Add a GitHub repository URL or upload a ZIP archive above.
          </p>
        ) : (
          <div className="overflow-visible">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-border bg-canvas text-xs text-muted">
                <tr>
                  <th className="px-5 py-3 font-medium">Project</th>
                  <th className="px-5 py-3 font-medium">Source</th>
                  <th className="px-5 py-3 font-medium">Status</th>
                  <th className="px-5 py-3 font-medium">Last Analyzed</th>
                  <th className="px-5 py-3 font-medium text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {repositories.map((repo) => {
                  const isActive = repo.repo_id === activeRepoId;
                  return (
                    <tr key={repo.repo_id} className={isActive ? 'bg-subtle/40' : 'hover:bg-canvas/50'}>
                      <td className="px-5 py-3.5 font-medium text-ink">{repo.name}</td>
                      <td className="px-5 py-3.5 text-xs capitalize text-muted">
                        {repo.source_type === 'github'
                          ? 'GitHub'
                          : repo.source_type === 'archive'
                            ? 'ZIP Archive'
                            : 'Sample'}
                      </td>
                      <td className="px-5 py-3.5">
                        <StatusBadge
                          tone={toneForSeverity(repo.status)}
                          label={humanizeRepoStatus(repo.status)}
                        />
                      </td>
                      <td className="px-5 py-3.5 text-xs text-muted">
                        {formatRelativeOrShortDate(repo.last_analyzed_at)}
                      </td>
                      <td className="px-5 py-3.5 text-right">
                        <div className="relative inline-flex items-center gap-2">
                          {(repo.status === 'failed' || (repo.status === 'ready' && repo.artifacts_available === false)) && (
                            repo.recovery_action === 'reupload_zip' ? (
                              <label className="cursor-pointer rounded-md border border-accent bg-accent px-3 py-1.5 text-xs font-medium text-white hover:bg-accent-hover">
                                <span>Re-upload ZIP</span>
                                <input
                                  type="file"
                                  accept=".zip,application/zip"
                                  className="hidden"
                                  onChange={async (e) => {
                                    const file = e.target.files?.[0];
                                    if (!file) return;
                                    try {
                                      const res = await apiClient.reuploadArchive(repo.repo_id, file);
                                      clearImpactCacheForRepo(repo.repo_id);
                                      trackJob(res.job);
                                      await refreshRepositories();
                                    } catch (err) {
                                      setFeedback({
                                        tone: 'error',
                                        text: err instanceof Error ? err.message : 'Unable to re-upload ZIP.',
                                      });
                                    }
                                  }}
                                />
                              </label>
                            ) : (
                              <button
                                type="button"
                                onClick={() => handleReanalyze(repo.repo_id)}
                                className="rounded-md border border-accent bg-accent px-3 py-1.5 text-xs font-medium text-white hover:bg-accent-hover"
                              >
                                {repo.status === 'ready' ? 'Restore' : 'Retry'}
                              </button>
                            )
                          )}
                          <button
                            type="button"
                            onClick={() => handleOpenProject(repo.repo_id)}
                            className="rounded-md border border-border bg-surface px-3 py-1.5 text-xs font-medium text-ink transition-colors hover:border-accent hover:text-accent"
                          >
                            Open Project
                          </button>
                          <button
                            type="button"
                            aria-label={`More actions for ${repo.name}`}
                            onClick={() =>
                              setOpenMenuId((cur) => (cur === repo.repo_id ? null : repo.repo_id))
                            }
                            className="rounded-md border border-border bg-surface p-1.5 text-muted hover:bg-subtle hover:text-ink"
                          >
                            <MoreHorizontal className="h-4 w-4" />
                          </button>

                          {openMenuId === repo.repo_id && (
                            <div className="absolute right-0 top-9 z-20 w-40 rounded-md border border-border bg-surface py-1 text-left text-xs shadow-sm">
                              <button
                                type="button"
                                disabled={repo.status === 'analyzing'}
                                onClick={() => handleReanalyze(repo.repo_id)}
                                className="flex w-full items-center gap-2 px-3 py-2 text-ink hover:bg-subtle disabled:opacity-40"
                              >
                                <RefreshCw className="h-3.5 w-3.5" />
                                <span>Reanalyze</span>
                              </button>
                              <button
                                type="button"
                                onClick={() => {
                                  setOpenMenuId(null);
                                  setDeleteTarget(repo);
                                }}
                                className="flex w-full items-center gap-2 px-3 py-2 text-danger hover:bg-[#FBF0EF]"
                              >
                                <Trash2 className="h-3.5 w-3.5" />
                                <span>Delete</span>
                              </button>
                            </div>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {deleteTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-ink/30 p-4">
          <div className="w-full max-w-md rounded-lg border border-border bg-surface p-6">
            <h3 className="text-base font-semibold text-ink">Delete Project</h3>
            <p className="mt-2 text-sm leading-6 text-muted">
              Delete this project? Its stored repository, analysis results and indexes will be permanently removed from CodeDNA. Your original GitHub repository will not be affected.
            </p>
            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                disabled={deleting}
                onClick={() => setDeleteTarget(null)}
                className="rounded-md border border-border bg-surface px-3.5 py-2 text-xs font-medium text-ink hover:bg-subtle disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={deleting}
                onClick={confirmDelete}
                className="rounded-md border border-danger bg-danger px-3.5 py-2 text-xs font-medium text-white disabled:opacity-50"
              >
                {deleting ? 'Deleting...' : 'Delete Project'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
