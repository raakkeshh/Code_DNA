import { Mail } from 'lucide-react';

export function Footer() {
  return (
    <footer className="mt-auto border-t border-border bg-canvas/80 px-4 py-2 text-[11px] leading-4 text-muted lg:px-8">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-center gap-x-2 gap-y-1 sm:min-h-[24px] sm:justify-between">
        <div className="flex flex-wrap items-center justify-center gap-x-1.5 gap-y-0.5 text-center">
          <span>© 2026 CodeDNA. All rights reserved.</span>
          <span aria-hidden="true">·</span>
          <span>Developed by Pandigunta Rakesh</span>
        </div>

        <div className="flex items-center gap-3">
          <a
            href="https://www.linkedin.com/in/pandigunta-rakesh-aa6456288/"
            target="_blank"
            rel="noopener noreferrer"
            aria-label="Pandigunta Rakesh on LinkedIn"
            title="LinkedIn"
            className="inline-flex items-center gap-1 text-muted transition-colors hover:text-ink"
          >
            <svg
              width="13"
              height="13"
              viewBox="0 0 24 24"
              fill="currentColor"
              aria-hidden="true"
            >
              <path d="M19 3a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h14m-.5 15.5v-5.3a3.26 3.26 0 0 0-3.26-3.26c-.85 0-1.84.52-2.28 1.3v-1.11h-2.79v8.37h2.79v-4.93c0-.77.62-1.4 1.39-1.4a1.4 1.4 0 0 1 1.4 1.4v4.93h2.75M6.88 8.56a1.68 1.68 0 0 0 1.68-1.68c0-.93-.75-1.69-1.68-1.69a1.69 1.69 0 0 0-1.69 1.69c0 .93.76 1.68 1.69 1.68m1.39 9.94v-8.37H5.5v8.37h2.77Z" />
            </svg>
            <span className="sr-only sm:not-sr-only">LinkedIn</span>
          </a>

          <a
            href="mailto:reddyrakesh5353@gmail.com"
            aria-label="Email Pandigunta Rakesh"
            title="reddyrakesh5353@gmail.com"
            className="inline-flex items-center gap-1 text-muted transition-colors hover:text-ink"
          >
            <Mail className="h-3.5 w-3.5" aria-hidden="true" />
            <span className="sr-only sm:not-sr-only">Email</span>
          </a>
        </div>
      </div>
    </footer>
  );
}
