import React from 'react';
import { Link } from 'react-router-dom';
import { AlertCircle, FolderGit2, Loader2 } from 'lucide-react';

export function LoadingState({ message = 'Loading...' }: { message?: string }) {
  return (
    <div className="flex items-center justify-center rounded-lg border border-border bg-surface py-16 text-sm text-muted">
      <Loader2 className="mr-2.5 h-4 w-4 animate-spin text-accent" />
      <span>{message}</span>
    </div>
  );
}

export function ErrorState({
  title = 'Something went wrong',
  message,
  action,
}: {
  title?: string;
  message: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="rounded-lg border border-[#E8C4C1] bg-[#FBF0EF] p-4 text-sm text-danger">
      <div className="flex items-start gap-3">
        <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
        <div className="flex-1">
          <p className="font-medium text-ink">{title}</p>
          <p className="mt-1 text-danger">{message}</p>
          {action && <div className="mt-3">{action}</div>}
        </div>
      </div>
    </div>
  );
}

export function EmptyRepoState({
  title = 'Select a project to continue',
  description = 'Choose an analyzed project from the top bar or analyze a new Python repository.',
}: {
  title?: string;
  description?: string;
}) {
  return (
    <div className="mx-auto max-w-lg rounded-lg border border-border bg-surface px-8 py-12 text-center">
      <FolderGit2 className="mx-auto h-7 w-7 text-accent" />
      <h2 className="mt-3 text-base font-semibold text-ink">{title}</h2>
      <p className="mt-1.5 text-sm text-muted">{description}</p>
      <Link
        to="/repositories"
        className="mt-5 inline-flex items-center rounded-md border border-accent bg-accent px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-accent-hover"
      >
        Open Projects
      </Link>
    </div>
  );
}
