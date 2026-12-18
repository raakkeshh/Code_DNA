import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { apiClient } from '../api/client';
import { EmptyRepoState, ErrorState, LoadingState } from '../components/StateViews';
import { StatusBadge, toneForSeverity } from '../components/StatusBadge';
import { useWorkspace } from '../context/WorkspaceContext';
import type { QualityReportResponse } from '../types/api';

function CategorySection({
  title,
  count,
  defaultOpen = false,
  children,
}: {
  title: string;
  count: number;
  defaultOpen?: boolean;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <section className="rounded-lg border border-border bg-surface">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center justify-between px-5 py-4 text-left hover:bg-canvas/50"
      >
        <div className="flex items-center gap-2.5">
          <span className="text-sm font-semibold text-ink">{title}</span>
          <span className="rounded-md border border-border bg-canvas px-2 py-0.5 text-[11px] font-medium tabular-nums text-muted">
            {count}
          </span>
        </div>
        {open ? (
          <ChevronDown className="h-4 w-4 text-muted" />
        ) : (
          <ChevronRight className="h-4 w-4 text-muted" />
        )}
      </button>
      {open && <div className="border-t border-border p-5">{children}</div>}
    </section>
  );
}

export function CodeQualityPage() {
  const { activeRepoId, activeRepo } = useWorkspace();
  const [report, setReport] = useState<QualityReportResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showDetailedMetrics, setShowDetailedMetrics] = useState(false);

  useEffect(() => {
    if (!activeRepoId || activeRepo?.status !== 'ready') return;
    let cancelled = false;
    setLoading(true);
    setError(null);
    apiClient
      .getQuality(activeRepoId, { sortBy: 'severity', sortDir: 'desc' })
      .then((res) => {
        if (!cancelled) setReport(res);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : 'Unable to load code health report');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeRepoId, activeRepo?.status]);

  if (!activeRepo || activeRepo.status !== 'ready') {
    return <EmptyRepoState />;
  }

  if (loading && !report) return <LoadingState message="Evaluating code health..." />;
  if (error) return <ErrorState message={error} />;
  if (!report) return null;

  const findings = report.findings || [];
  const criticalAndHigh = findings.filter(
    (f) => f.severity === 'critical' || f.severity === 'high',
  );
  const highCoupled = (report.coupling_metrics || []).filter((c) => c.is_highly_coupled);
  const complexFunctions = (report.complexity_metrics || []).filter(
    (c) => c.cyclomatic_complexity >= 6,
  );
  const unusedFindings = findings.filter(
    (f) =>
      f.category.toLowerCase().includes('unused') ||
      f.rule_id.toLowerCase().includes('unused') ||
      f.rule_id.toLowerCase().includes('unreferenced'),
  );
  const otherFindings = findings.filter(
    (f) =>
      f.severity !== 'critical' &&
      f.severity !== 'high' &&
      !unusedFindings.some((u) => u.finding_id === f.finding_id),
  );

  const score = report.summary.quality_score;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-ink">Code Health</h1>
        <p className="mt-1 text-sm text-muted">
          Prioritized maintainability findings and concrete suggestions to simplify complex code.
        </p>
      </div>

      {/* Single prominent Code Health score */}
      <section className="flex flex-wrap items-center justify-between gap-4 rounded-lg border border-border bg-surface p-6">
        <div>
          <div className="text-xs font-medium uppercase tracking-wide text-muted">
            Overall Code Health Score
          </div>
          <div className="mt-2 flex items-baseline gap-2.5">
            <span className="text-4xl font-semibold tabular-nums text-ink">
              {score !== null ? score.toFixed(0) : '—'}
            </span>
            <span className="text-sm text-muted">/ 100</span>
          </div>
          <p className="mt-1.5 text-xs text-muted">
            Heuristic indicator based on complexity, coupling, circular dependencies, and static smells.
          </p>
        </div>

        <button
          type="button"
          onClick={() => setShowDetailedMetrics((v) => !v)}
          className="rounded-md border border-border bg-canvas px-3.5 py-2 text-xs font-medium text-ink hover:bg-subtle"
        >
          {showDetailedMetrics ? 'Hide Detailed Metrics' : 'View Detailed Complexity & Coupling'}
        </button>
      </section>

      {/* Expandable Findings Categories */}
      <div className="space-y-3">
        <CategorySection
          title="Critical & High-Priority Issues"
          count={criticalAndHigh.length}
          defaultOpen={criticalAndHigh.length > 0}
        >
          {criticalAndHigh.length === 0 ? (
            <p className="text-xs text-muted">No critical or high-priority maintainability issues detected.</p>
          ) : (
            <div className="space-y-3">
              {criticalAndHigh.map((f) => (
                <div key={f.finding_id} className="rounded-md border border-border bg-canvas p-4 text-xs space-y-1.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-semibold text-ink">{f.message}</span>
                    <StatusBadge tone={toneForSeverity(f.severity)} label={f.severity} />
                  </div>
                  <div className="text-muted">
                    Where:{' '}
                    {f.file_path ? (
                      <Link
                        to={`/explorer?file=${encodeURIComponent(f.file_path)}&line=${f.start_line || 1}`}
                        className="font-mono text-accent hover:underline"
                      >
                        {f.file_path}:L{f.start_line || 1}
                      </Link>
                    ) : (
                      <span className="font-mono text-ink">{f.qualified_name}</span>
                    )}
                  </div>
                  <div className="text-muted">
                    Why it matters: Category <span className="text-ink">{f.category.replace(/_/g, ' ')}</span> ({f.qualified_name}).
                  </div>
                  <div className="text-ink">
                    <span className="font-medium">How to address:</span> {f.recommendation}
                  </div>
                </div>
              ))}
            </div>
          )}
        </CategorySection>

        <CategorySection
          title="Circular Dependencies"
          count={report.circular_dependencies.length}
          defaultOpen={report.circular_dependencies.length > 0}
        >
          {report.circular_dependencies.length === 0 ? (
            <p className="text-xs text-muted">No circular dependencies detected between internal modules.</p>
          ) : (
            <div className="space-y-3">
              {report.circular_dependencies.map((cyc) => (
                <div key={cyc.cycle_id} className="rounded-md border border-border bg-canvas p-4 text-xs space-y-1.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-mono font-semibold text-ink">
                      {cyc.cycle_path.join(' → ')}
                    </span>
                    <StatusBadge tone={toneForSeverity(cyc.severity)} label={cyc.severity} />
                  </div>
                  <p className="text-muted">
                    Why it matters: Mutual module cycles make changes harder to isolate and test cleanly.
                  </p>
                  <p className="text-ink">
                    <span className="font-medium">How to address:</span> {cyc.recommendation}
                  </p>
                </div>
              ))}
            </div>
          )}
        </CategorySection>

        <CategorySection title="Complex Functions" count={complexFunctions.length}>
          {complexFunctions.length === 0 ? (
            <p className="text-xs text-muted">All analyzed functions keep branching complexity low (1–5).</p>
          ) : (
            <div className="space-y-2.5">
              {complexFunctions.slice(0, 25).map((fn) => (
                <div
                  key={`${fn.qualified_name}-${fn.start_line}`}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-canvas px-4 py-3 text-xs"
                >
                  <div>
                    <Link
                      to={`/explorer?file=${encodeURIComponent(fn.file_path)}&line=${fn.start_line}`}
                      className="font-mono font-semibold text-ink hover:text-accent hover:underline"
                    >
                      {fn.qualified_name}
                    </Link>
                    <p className="mt-0.5 text-muted">
                      {fn.file_path}:L{fn.start_line} · Nesting depth {fn.max_nesting_depth} · Consider splitting into smaller helper functions.
                    </p>
                  </div>
                  <StatusBadge
                    tone={fn.cyclomatic_complexity > 10 ? 'danger' : 'warning'}
                    label={`Complexity ${fn.cyclomatic_complexity}`}
                  />
                </div>
              ))}
            </div>
          )}
        </CategorySection>

        <CategorySection title="Highly Dependent Components" count={highCoupled.length}>
          {highCoupled.length === 0 ? (
            <p className="text-xs text-muted">No unusually tightly coupled modules detected.</p>
          ) : (
            <div className="space-y-2.5">
              {highCoupled.map((cm) => (
                <div
                  key={cm.file_path}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-canvas px-4 py-3 text-xs"
                >
                  <div>
                    <Link
                      to={`/explorer?file=${encodeURIComponent(cm.file_path)}&line=1`}
                      className="font-mono font-semibold text-ink hover:text-accent hover:underline"
                    >
                      {cm.file_path}
                    </Link>
                    <p className="mt-0.5 text-muted">
                      Relies on {cm.fan_out} internal files and is imported/called by {cm.fan_in} files.
                    </p>
                  </div>
                  <StatusBadge tone="warning" label="High coupling" />
                </div>
              ))}
            </div>
          )}
        </CategorySection>

        <CategorySection title="Potentially Unused Code" count={unusedFindings.length}>
          {unusedFindings.length === 0 ? (
            <p className="text-xs text-muted">No unused imports or unreferenced internal components flagged.</p>
          ) : (
            <div className="space-y-2.5">
              {unusedFindings.map((f) => (
                <div key={f.finding_id} className="rounded-md border border-border bg-canvas p-3.5 text-xs space-y-1">
                  <div className="font-medium text-ink">{f.message}</div>
                  {f.file_path && (
                    <Link
                      to={`/explorer?file=${encodeURIComponent(f.file_path)}&line=${f.start_line || 1}`}
                      className="block font-mono text-accent hover:underline"
                    >
                      {f.file_path}:L{f.start_line || 1}
                    </Link>
                  )}
                  <p className="text-muted">{f.recommendation}</p>
                </div>
              ))}
            </div>
          )}
        </CategorySection>

        <CategorySection title="Other Maintainability Findings" count={otherFindings.length}>
          {otherFindings.length === 0 ? (
            <p className="text-xs text-muted">No additional maintainability findings.</p>
          ) : (
            <div className="space-y-2.5">
              {otherFindings.slice(0, 40).map((f) => (
                <div key={f.finding_id} className="rounded-md border border-border bg-canvas p-3.5 text-xs space-y-1">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-medium text-ink">{f.message}</span>
                    <StatusBadge tone={toneForSeverity(f.severity)} label={f.severity} />
                  </div>
                  {f.file_path && (
                    <Link
                      to={`/explorer?file=${encodeURIComponent(f.file_path)}&line=${f.start_line || 1}`}
                      className="block font-mono text-accent hover:underline"
                    >
                      {f.file_path}:L{f.start_line || 1}
                    </Link>
                  )}
                  <p className="text-muted">{f.recommendation}</p>
                </div>
              ))}
            </div>
          )}
        </CategorySection>
      </div>

      {/* Detailed metrics available on demand */}
      {showDetailedMetrics && (
        <section className="rounded-lg border border-border bg-surface p-5 space-y-4">
          <h2 className="text-sm font-semibold text-ink">Detailed Complexity & Coupling Summary</h2>
          <div className="grid grid-cols-2 gap-4 text-xs sm:grid-cols-4">
            <div>
              <div className="text-muted">Average Complexity</div>
              <div className="mt-1 font-mono text-base font-semibold text-ink">
                {report.summary.average_complexity ?? 'N/A'}
              </div>
            </div>
            <div>
              <div className="text-muted">Max Complexity</div>
              <div className="mt-1 font-mono text-base font-semibold text-ink">
                {report.summary.maximum_complexity ?? 'N/A'}
              </div>
            </div>
            <div>
              <div className="text-muted">Dependency Density</div>
              <div className="mt-1 font-mono text-base font-semibold text-ink">
                {report.summary.dependency_density}
              </div>
            </div>
            <div>
              <div className="text-muted">Total Findings</div>
              <div className="mt-1 font-mono text-base font-semibold text-ink">
                {report.summary.total_findings}
              </div>
            </div>
          </div>
        </section>
      )}
    </div>
  );
}
