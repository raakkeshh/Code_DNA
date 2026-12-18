import React, { useState } from 'react';
import { NavLink, useNavigate } from 'react-router-dom';
import {
  Activity,
  Code2,
  FolderGit2,
  GitBranch,
  HeartPulse,
  LayoutDashboard,
  Loader2,
  Menu,
  MessageSquare,
  Plus,
  Settings,
  X,
} from 'lucide-react';
import { useWorkspace } from '../context/WorkspaceContext';
import { humanizeStageName } from '../utils/stageLabels';
import { Footer } from './Footer';
import { CodeDNALogo } from './Logo';

const PRIMARY_NAV = [
  { to: '/', label: 'Dashboard', icon: LayoutDashboard },
  { to: '/repositories', label: 'Projects', icon: FolderGit2 },
  { to: '/explorer', label: 'Explore Code', icon: Code2 },
  { to: '/graph', label: 'Dependencies', icon: GitBranch },
  { to: '/impact', label: 'Change Impact', icon: Activity },
  { to: '/quality', label: 'Code Health', icon: HeartPulse },
  { to: '/assistant', label: 'Ask CodeDNA', icon: MessageSquare },
];

export function Layout({ children }: { children: React.ReactNode }) {
  const [mobileOpen, setMobileOpen] = useState(false);
  const {
    repositories,
    activeRepoId,
    activeRepo,
    activeJob,
    setActiveRepoId,
  } = useWorkspace();
  const navigate = useNavigate();

  const isAnalyzingActive =
    Boolean(activeJob) &&
    activeJob?.repo_id === activeRepo?.repo_id &&
    (activeJob?.status === 'queued' || activeJob?.status === 'running');

  const navLinkClass = ({ isActive }: { isActive: boolean }) =>
    `group flex items-center gap-2.5 rounded-md border-l-2 px-3 py-2 text-[13px] transition-colors ${
      isActive
        ? 'border-accent bg-subtle font-semibold text-ink'
        : 'border-transparent font-medium text-muted hover:bg-subtle/60 hover:text-ink'
    }`;

  const renderSidebarLinks = () => (
    <div className="flex flex-1 flex-col justify-between px-2.5 py-4">
      <nav className="space-y-0.5" aria-label="Primary navigation">
        {PRIMARY_NAV.map(({ to, label, icon: Icon }) => (
          <NavLink
            key={to}
            to={to}
            end={to === '/'}
            onClick={() => setMobileOpen(false)}
            className={navLinkClass}
          >
            <Icon className="h-4 w-4 shrink-0" />
            <span>{label}</span>
          </NavLink>
        ))}
      </nav>

      <div className="border-t border-border pt-3">
        <NavLink
          to="/settings"
          onClick={() => setMobileOpen(false)}
          className={navLinkClass}
        >
          <Settings className="h-4 w-4 shrink-0" />
          <span>Settings</span>
        </NavLink>
      </div>
    </div>
  );

  return (
    <div className="min-h-screen bg-canvas text-ink lg:flex">
      {/* Compact left sidebar */}
      <aside className="hidden lg:flex lg:w-56 lg:shrink-0 lg:flex-col lg:border-r lg:border-border lg:bg-surface">
        <div className="flex h-14 items-center border-b border-border px-4">
          <NavLink to="/" className="focus:outline-none">
            <CodeDNALogo />
          </NavLink>
        </div>
        {renderSidebarLinks()}
      </aside>

      {/* Mobile slide-over navigation */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <div
            className="fixed inset-0 bg-ink/25"
            onClick={() => setMobileOpen(false)}
            aria-hidden="true"
          />
          <aside className="relative z-10 flex w-64 flex-col border-r border-border bg-surface">
            <div className="flex h-14 items-center justify-between border-b border-border px-4">
              <CodeDNALogo />
              <button
                type="button"
                onClick={() => setMobileOpen(false)}
                aria-label="Close navigation menu"
                className="rounded-md p-1 text-muted hover:bg-subtle hover:text-ink"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            {renderSidebarLinks()}
          </aside>
        </div>
      )}

      {/* Main workspace area + natural non-fixed footer */}
      <div className="flex min-h-screen min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-14 items-center justify-between gap-3 border-b border-border bg-surface px-4 lg:px-8">
          <div className="flex min-w-0 items-center gap-3">
            <button
              type="button"
              onClick={() => setMobileOpen(true)}
              aria-label="Open navigation menu"
              className="rounded-md border border-border p-1.5 text-ink hover:bg-subtle lg:hidden"
            >
              <Menu className="h-4 w-4" />
            </button>

            {repositories.length > 0 && (
              <div className="flex items-center gap-2.5">
                <label htmlFor="repo-switcher" className="sr-only">
                  Active Project
                </label>
                <select
                  id="repo-switcher"
                  value={activeRepoId}
                  onChange={(e) => setActiveRepoId(e.target.value)}
                  className="max-w-[180px] rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs font-medium text-ink focus:border-accent focus:outline-none sm:max-w-[260px]"
                >
                  {repositories.map((r) => (
                    <option key={r.repo_id} value={r.repo_id}>
                      {r.name}
                    </option>
                  ))}
                </select>

                {isAnalyzingActive && activeJob && (
                  <span className="hidden items-center gap-1.5 text-xs text-muted sm:inline-flex">
                    <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" />
                    <span>
                      {humanizeStageName(activeJob.current_stage)} ({activeJob.progress_percent}%)
                    </span>
                  </span>
                )}
              </div>
            )}
          </div>

          <button
            type="button"
            onClick={() => navigate('/repositories?add=1')}
            className="inline-flex items-center gap-1.5 rounded-md border border-accent bg-accent px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-accent-hover"
          >
            <Plus className="h-3.5 w-3.5" />
            <span>New Project</span>
          </button>
        </header>

        <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-6 lg:px-8 lg:py-8">
          {children}
        </main>

        <Footer />
      </div>
    </div>
  );
}
