import React, { useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { Eye, EyeOff, Loader2 } from 'lucide-react';
import { Footer } from '../components/Footer';
import { CodeDNALogo } from '../components/Logo';
import { useAuth } from '../context/AuthContext';

export function AuthPage({ initialMode = 'login' }: { initialMode?: 'login' | 'signup' }) {
  const { login, register, sessionExpiredNotice, clearSessionNotice } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [mode, setMode] = useState<'login' | 'signup'>(initialMode);

  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const redirectTo =
    (location.state as { from?: string } | null)?.from &&
    !String((location.state as { from?: string }).from).startsWith('/login')
      ? String((location.state as { from?: string }).from)
      : '/';

  const switchMode = (nextMode: 'login' | 'signup') => {
    setMode(nextMode);
    setError(null);
    clearSessionNotice();
    navigate(nextMode === 'signup' ? '/signup' : '/login', { replace: true });
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (submitting) return;
    setError(null);
    clearSessionNotice();

    const cleanEmail = email.trim().toLowerCase();
    if (!cleanEmail || !cleanEmail.includes('@')) {
      setError('Enter a valid email address.');
      return;
    }

    if (mode === 'signup') {
      const cleanName = name.trim();
      if (cleanName.length < 2) {
        setError('Full name must be at least 2 characters.');
        return;
      }
      if (password.length < 8) {
        setError('Password must be at least 8 characters and include a number or symbol.');
        return;
      }
    } else if (!password) {
      setError('Password is required.');
      return;
    }

    setSubmitting(true);
    try {
      if (mode === 'signup') {
        await register(name.trim(), cleanEmail, password);
      } else {
        await login(cleanEmail, password);
      }
      navigate(redirectTo, { replace: true });
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : mode === 'signup'
            ? 'Unable to create your account.'
            : 'Unable to sign in.',
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen flex-col bg-canvas text-ink">
      <div className="grid flex-1 grid-cols-1 lg:grid-cols-12">
        {/* Left Branding Panel — deep muted sage-green with dependency-network pattern & original logo */}
        <section
          aria-label="CodeDNA branding"
          className="relative flex flex-col justify-center overflow-hidden bg-[#354B45] px-8 py-12 text-[#F7F5EF] lg:col-span-6 lg:px-16"
        >
          {/* Subtle architectural dependency-network motif */}
          <svg
            aria-hidden="true"
            viewBox="0 0 420 420"
            fill="none"
            className="pointer-events-none absolute -right-12 -top-8 h-[420px] w-[420px] opacity-15"
          >
            <circle cx="95" cy="90" r="5" fill="#F7F5EF" />
            <circle cx="240" cy="70" r="4" fill="#F7F5EF" />
            <circle cx="330" cy="175" r="6" fill="#B86A4B" />
            <circle cx="155" cy="220" r="5" fill="#F7F5EF" />
            <circle cx="285" cy="310" r="4" fill="#F7F5EF" />
            <circle cx="80" cy="330" r="4" fill="#B86A4B" />
            <line x1="95" y1="90" x2="240" y2="70" stroke="#F7F5EF" strokeWidth="1.2" />
            <line x1="240" y1="70" x2="330" y2="175" stroke="#F7F5EF" strokeWidth="1.2" />
            <line x1="95" y1="90" x2="155" y2="220" stroke="#F7F5EF" strokeWidth="1.2" />
            <line x1="155" y1="220" x2="330" y2="175" stroke="#B86A4B" strokeWidth="1.4" />
            <line x1="155" y1="220" x2="285" y2="310" stroke="#F7F5EF" strokeWidth="1.2" />
            <line x1="80" y1="330" x2="155" y2="220" stroke="#B86A4B" strokeWidth="1.2" strokeDasharray="4 4" />
          </svg>

          <div className="relative z-10 mx-auto max-w-md lg:mx-0">
            <CodeDNALogo
              size={64}
              textClassName="text-3xl font-semibold tracking-tight text-[#F7F5EF]"
            />
            <p className="mt-5 text-xl font-medium leading-snug text-[#F7F5EF]/95">
              Understand your code. Change with confidence.
            </p>
            <p className="mt-3 text-sm leading-6 text-[#D8E2DD]">
              Static dependency mapping, change impact analysis, maintainability insights, and citation-verified answers for Python codebases.
            </p>
          </div>
        </section>

        {/* Right Authentication Form Panel */}
        <section className="flex items-center justify-center px-6 py-12 lg:col-span-6 lg:px-14">
          <div className="w-full max-w-md rounded-lg border border-border bg-surface p-7 sm:p-8">
            <div className="mb-6 flex rounded-md border border-border bg-canvas p-1 text-xs font-medium">
              <button
                type="button"
                onClick={() => switchMode('login')}
                className={`flex-1 rounded py-2 transition-colors ${
                  mode === 'login' ? 'bg-surface font-semibold text-ink' : 'text-muted hover:text-ink'
                }`}
              >
                Sign In
              </button>
              <button
                type="button"
                onClick={() => switchMode('signup')}
                className={`flex-1 rounded py-2 transition-colors ${
                  mode === 'signup' ? 'bg-surface font-semibold text-ink' : 'text-muted hover:text-ink'
                }`}
              >
                Sign Up
              </button>
            </div>

            <h1 className="text-xl font-semibold tracking-tight text-ink">
              {mode === 'login' ? 'Sign in to CodeDNA' : 'Create your CodeDNA account'}
            </h1>
            <p className="mt-1 text-xs text-muted">
              {mode === 'login'
                ? 'Access your analyzed projects, dependency graphs, and change impact checks.'
                : 'Start analyzing Python repositories in an isolated personal workspace.'}
            </p>

            {sessionExpiredNotice && !error && (
              <div
                role="alert"
                className="mt-4 rounded-md border border-[#E6CFA8] bg-[#FAF3E6] px-3.5 py-2.5 text-xs text-warning"
              >
                {sessionExpiredNotice}
              </div>
            )}

            {error && (
              <div
                role="alert"
                className="mt-4 rounded-md border border-[#E8C4C1] bg-[#FBF0EF] px-3.5 py-2.5 text-xs text-danger"
              >
                {error}
              </div>
            )}

            <form onSubmit={handleSubmit} className="mt-5 space-y-4" noValidate>
              {mode === 'signup' && (
                <div>
                  <label htmlFor="auth-full-name" className="block text-xs font-medium text-ink">
                    Full name
                  </label>
                  <input
                    id="auth-full-name"
                    type="text"
                    autoComplete="name"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="Pandigunta Rakesh"
                    className="mt-1.5 w-full rounded-md border border-border bg-canvas px-3 py-2 text-sm text-ink focus:border-accent focus:outline-none"
                    required
                  />
                </div>
              )}

              <div>
                <label htmlFor="auth-email" className="block text-xs font-medium text-ink">
                  Email address
                </label>
                <input
                  id="auth-email"
                  type="email"
                  autoComplete="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="you@example.com"
                  className="mt-1.5 w-full rounded-md border border-border bg-canvas px-3 py-2 text-sm text-ink focus:border-accent focus:outline-none"
                  required
                />
              </div>

              <div>
                <label htmlFor="auth-password" className="block text-xs font-medium text-ink">
                  Password
                </label>
                <div className="relative mt-1.5">
                  <input
                    id="auth-password"
                    type={showPassword ? 'text' : 'password'}
                    autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder={mode === 'signup' ? 'At least 8 characters with a number or symbol' : 'Enter your password'}
                    className="w-full rounded-md border border-border bg-canvas py-2 pl-3 pr-10 text-sm text-ink focus:border-accent focus:outline-none"
                    required
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword((v) => !v)}
                    aria-label={showPassword ? 'Hide password' : 'Show password'}
                    className="absolute right-2.5 top-1/2 -translate-y-1/2 rounded p-1 text-muted hover:text-ink"
                  >
                    {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                  </button>
                </div>
              </div>

              <button
                type="submit"
                disabled={submitting}
                className="flex w-full items-center justify-center gap-2 rounded-md border border-accent bg-accent px-4 py-2.5 text-sm font-medium text-white transition-colors hover:bg-accent-hover disabled:opacity-50"
              >
                {submitting && <Loader2 className="h-4 w-4 animate-spin" />}
                <span>
                  {submitting
                    ? mode === 'login'
                      ? 'Signing in...'
                      : 'Creating account...'
                    : mode === 'login'
                      ? 'Sign In'
                      : 'Create Account'}
                </span>
              </button>
            </form>
          </div>
        </section>
      </div>

      <Footer />
    </div>
  );
}
