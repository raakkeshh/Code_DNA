export const USER_PIPELINE_STEPS = [
  { key: 'reading', label: 'Reading repository', backendStages: ['queued', 'cloning', 'scanning'] },
  { key: 'understanding', label: 'Understanding code', backendStages: ['parsing'] },
  { key: 'dependencies', label: 'Analyzing dependencies', backendStages: ['graph_construction'] },
  { key: 'insights', label: 'Preparing insights', backendStages: ['quality_analysis', 'indexing'] },
  { key: 'ready', label: 'Ready', backendStages: ['ready'] },
] as const;

export function humanizeStageName(stage: string | null | undefined): string {
  const s = (stage || '').toLowerCase();
  if (s === 'queued' || s === 'cloning' || s === 'scanning') return 'Reading repository';
  if (s === 'parsing') return 'Understanding code';
  if (s === 'graph_construction') return 'Analyzing dependencies';
  if (s === 'quality_analysis' || s === 'indexing') return 'Preparing insights';
  if (s === 'ready' || s === 'completed') return 'Ready';
  if (s === 'failed') return 'Analysis failed';
  return 'Analyzing';
}

export function humanizeRepoStatus(status: string | null | undefined): string {
  const s = (status || '').toLowerCase();
  if (s === 'ready') return 'Ready';
  if (s === 'analyzing') return 'Analyzing';
  if (s === 'failed') return 'Needs attention';
  if (s === 'registered') return 'Pending';
  return s || 'Unknown';
}

export function formatRelativeOrShortDate(iso: string | null | undefined): string {
  if (!iso) return 'Not analyzed yet';
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return 'Not analyzed yet';
  return dt.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
}
