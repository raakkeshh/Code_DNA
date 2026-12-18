import React, { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { Loader2, LogOut, Mail } from 'lucide-react';
import { apiClient } from '../api/client';
import { CodeDNALogo } from '../components/Logo';
import { useAuth } from '../context/AuthContext';
import { useWorkspace } from '../context/WorkspaceContext';
import type { StorageSummaryResponse } from '../types/api';

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function SettingsPage() {
  const { user, logout, updateLocalUser } = useAuth();
  const { clearAllImpactCaches } = useWorkspace();
  const navigate = useNavigate();

  // Profile state
  const [name, setName] = useState(user?.name || '');
  const [email, setEmail] = useState(user?.email || '');
  const [savingProfile, setSavingProfile] = useState(false);
  const [profileMsg, setProfileMsg] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);

  // Password state
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [savingPassword, setSavingPassword] = useState(false);
  const [passwordMsg, setPasswordMsg] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);

  // Storage summary state
  const [storage, setStorage] = useState<StorageSummaryResponse | null>(null);
  const [loadingStorage, setLoadingStorage] = useState(true);
  const [loggingOut, setLoggingOut] = useState(false);

  useEffect(() => {
    setName(user?.name || '');
    setEmail(user?.email || '');
  }, [user?.name, user?.email]);

  useEffect(() => {
    let cancelled = false;
    setLoadingStorage(true);
    apiClient
      .getStorageSummary()
      .then((res) => {
        if (!cancelled) setStorage(res);
      })
      .catch(() => {
        if (!cancelled) setStorage(null);
      })
      .finally(() => {
        if (!cancelled) setLoadingStorage(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const handleProfileSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (savingProfile) return;
    setProfileMsg(null);
    const cleanName = name.trim();
    const cleanEmail = email.trim().toLowerCase();
    if (cleanName.length < 2) {
      setProfileMsg({ tone: 'error', text: 'Full name must be at least 2 characters.' });
      return;
    }
    if (!cleanEmail || !cleanEmail.includes('@')) {
      setProfileMsg({ tone: 'error', text: 'Enter a valid email address.' });
      return;
    }

    setSavingProfile(true);
    try {
      const updated = await apiClient.updateProfile({ name: cleanName, email: cleanEmail });
      updateLocalUser(updated);
      setProfileMsg({ tone: 'success', text: 'Profile updated.' });
    } catch (err) {
      setProfileMsg({
        tone: 'error',
        text: err instanceof Error ? err.message : 'Unable to update profile.',
      });
    } finally {
      setSavingProfile(false);
    }
  };

  const handlePasswordChange = async (e: React.FormEvent) => {
    e.preventDefault();
    if (savingPassword) return;
    setPasswordMsg(null);

    if (!currentPassword) {
      setPasswordMsg({ tone: 'error', text: 'Enter your current password.' });
      return;
    }
    if (newPassword.length < 8) {
      setPasswordMsg({
        tone: 'error',
        text: 'New password must be at least 8 characters and include a number or symbol.',
      });
      return;
    }
    if (newPassword !== confirmPassword) {
      setPasswordMsg({ tone: 'error', text: 'New password and confirmation do not match.' });
      return;
    }

    setSavingPassword(true);
    try {
      await apiClient.changePassword({
        current_password: currentPassword,
        new_password: newPassword,
      });
      setCurrentPassword('');
      setNewPassword('');
      setConfirmPassword('');
      setPasswordMsg({
        tone: 'success',
        text: 'Password changed. Other active sessions were signed out.',
      });
    } catch (err) {
      setPasswordMsg({
        tone: 'error',
        text: err instanceof Error ? err.message : 'Unable to update password.',
      });
    } finally {
      setSavingPassword(false);
    }
  };

  const handleLogout = async () => {
    setLoggingOut(true);
    clearAllImpactCaches();
    await logout();
    navigate('/login', { replace: true });
  };

  return (
    <div className="max-w-3xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-ink">Settings</h1>
        <p className="mt-1 text-sm text-muted">
          Manage your profile, account security, and stored project data.
        </p>
      </div>

      {/* My Profile */}
      <form onSubmit={handleProfileSave} className="rounded-lg border border-border bg-surface p-5 space-y-4">
        <h2 className="text-sm font-semibold text-ink">My Profile</h2>

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor="settings-name" className="block text-xs font-medium text-ink">
              Full name
            </label>
            <input
              id="settings-name"
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="mt-1.5 w-full rounded-md border border-border bg-canvas px-3 py-2 text-sm text-ink focus:border-accent focus:outline-none"
              required
            />
          </div>
          <div>
            <label htmlFor="settings-email" className="block text-xs font-medium text-ink">
              Email address
            </label>
            <input
              id="settings-email"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className="mt-1.5 w-full rounded-md border border-border bg-canvas px-3 py-2 text-sm text-ink focus:border-accent focus:outline-none"
              required
            />
          </div>
        </div>

        {profileMsg && (
          <p className={`text-xs ${profileMsg.tone === 'error' ? 'text-danger' : 'text-success'}`}>
            {profileMsg.text}
          </p>
        )}

        <div>
          <button
            type="submit"
            disabled={savingProfile}
            className="inline-flex items-center gap-1.5 rounded-md border border-accent bg-accent px-4 py-2 text-xs font-medium text-white transition-colors hover:bg-accent-hover disabled:opacity-50"
          >
            {savingProfile && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            <span>Save Profile</span>
          </button>
        </div>
      </form>

      {/* Security */}
      <form onSubmit={handlePasswordChange} className="rounded-lg border border-border bg-surface p-5 space-y-4">
        <h2 className="text-sm font-semibold text-ink">Security</h2>

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <div>
            <label htmlFor="settings-cur-pw" className="block text-xs font-medium text-ink">
              Current password
            </label>
            <input
              id="settings-cur-pw"
              type="password"
              value={currentPassword}
              onChange={(e) => setCurrentPassword(e.target.value)}
              className="mt-1.5 w-full rounded-md border border-border bg-canvas px-3 py-2 text-sm text-ink focus:border-accent focus:outline-none"
              required
            />
          </div>
          <div>
            <label htmlFor="settings-new-pw" className="block text-xs font-medium text-ink">
              New password
            </label>
            <input
              id="settings-new-pw"
              type="password"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              className="mt-1.5 w-full rounded-md border border-border bg-canvas px-3 py-2 text-sm text-ink focus:border-accent focus:outline-none"
              required
            />
          </div>
          <div>
            <label htmlFor="settings-confirm-pw" className="block text-xs font-medium text-ink">
              Confirm new password
            </label>
            <input
              id="settings-confirm-pw"
              type="password"
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              className="mt-1.5 w-full rounded-md border border-border bg-canvas px-3 py-2 text-sm text-ink focus:border-accent focus:outline-none"
              required
            />
          </div>
        </div>

        {passwordMsg && (
          <p className={`text-xs ${passwordMsg.tone === 'error' ? 'text-danger' : 'text-success'}`}>
            {passwordMsg.text}
          </p>
        )}

        <div>
          <button
            type="submit"
            disabled={savingPassword}
            className="inline-flex items-center gap-1.5 rounded-md border border-border bg-surface px-4 py-2 text-xs font-medium text-ink transition-colors hover:border-accent hover:text-accent disabled:opacity-50"
          >
            {savingPassword && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            <span>Change Password</span>
          </button>
        </div>
      </form>

      {/* Storage and Data */}
      <section className="rounded-lg border border-border bg-surface p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-ink">Storage and Data</h2>
          <Link to="/repositories" className="text-xs font-medium text-accent hover:underline">
            Manage Projects
          </Link>
        </div>

        {loadingStorage ? (
          <p className="text-xs text-muted">Calculating storage usage...</p>
        ) : !storage ? (
          <p className="text-xs text-muted">Storage metrics unavailable right now.</p>
        ) : (
          <div className="grid grid-cols-2 gap-4 text-xs sm:grid-cols-4">
            <div>
              <div className="text-muted">Total Projects</div>
              <div className="mt-1 text-lg font-semibold tabular-nums text-ink">
                {storage.total_projects}
              </div>
            </div>
            <div>
              <div className="text-muted">Analyzed Files</div>
              <div className="mt-1 text-lg font-semibold tabular-nums text-ink">
                {storage.total_analyzed_files}
              </div>
            </div>
            <div>
              <div className="text-muted">Repository Storage</div>
              <div className="mt-1 text-lg font-semibold tabular-nums text-ink">
                {formatBytes(storage.repository_storage_bytes)}
              </div>
            </div>
            <div>
              <div className="text-muted">Generated Artifacts</div>
              <div className="mt-1 text-lg font-semibold tabular-nums text-ink">
                {formatBytes(storage.artifact_storage_bytes)}
              </div>
            </div>
          </div>
        )}
      </section>

      {/* About CodeDNA */}
      <section className="rounded-lg border border-border bg-surface p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <CodeDNALogo size={32} />
            <span className="rounded border border-border bg-canvas px-2 py-0.5 font-mono text-[11px] text-muted">
              v1.0.0
            </span>
          </div>
          <span className="text-xs text-muted">Developed by Pandigunta Rakesh</span>
        </div>

        <div className="flex flex-wrap items-center gap-4 pt-1 text-xs">
          <a
            href="https://www.linkedin.com/in/pandigunta-rakesh-aa6456288/"
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1.5 font-medium text-ink hover:text-accent"
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
              <path d="M19 3a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h14m-.5 15.5v-5.3a3.26 3.26 0 0 0-3.26-3.26c-.85 0-1.84.52-2.28 1.3v-1.11h-2.79v8.37h2.79v-4.93c0-.77.62-1.4 1.39-1.4a1.4 1.4 0 0 1 1.4 1.4v4.93h2.75M6.88 8.56a1.68 1.68 0 0 0 1.68-1.68c0-.93-.75-1.69-1.68-1.69a1.69 1.69 0 0 0-1.69 1.69c0 .93.76 1.68 1.69 1.68m1.39 9.94v-8.37H5.5v8.37h2.77Z" />
            </svg>
            <span>LinkedIn Profile</span>
          </a>
          <a
            href="mailto:reddyrakesh5353@gmail.com"
            className="inline-flex items-center gap-1.5 font-medium text-ink hover:text-accent"
          >
            <Mail className="h-3.5 w-3.5" aria-hidden="true" />
            <span>reddyrakesh5353@gmail.com</span>
          </a>
        </div>
      </section>

      {/* Logout */}
      <section className="flex items-center justify-between rounded-lg border border-border bg-surface p-5">
        <div>
          <h2 className="text-sm font-semibold text-ink">Sign Out</h2>
          <p className="mt-0.5 text-xs text-muted">
            End your active session and clear cached workspace data in this browser.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void handleLogout()}
          disabled={loggingOut}
          className="inline-flex items-center gap-1.5 rounded-md border border-[#E8C4C1] bg-[#FBF0EF] px-4 py-2 text-xs font-medium text-danger transition-colors hover:bg-[#F7E4E2] disabled:opacity-50"
        >
          <LogOut className="h-3.5 w-3.5" />
          <span>{loggingOut ? 'Signing out...' : 'Logout'}</span>
        </button>
      </section>
    </div>
  );
}
