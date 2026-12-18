import React from 'react';
import { Link } from 'react-router-dom';
import type { EvidenceCitation } from '../types/api';
import { highlightPythonLine } from '../utils/pythonHighlight';

interface MarkdownAnswerProps {
  content: string;
  citations?: EvidenceCitation[];
}

function renderInline(
  text: string,
  citationById: Map<string, EvidenceCitation>,
  keyPrefix: string,
): React.ReactNode[] {
  const tokenRe = /(\*\*[^*]+\*\*|\*[^*\n]+\*|`[^`]+`|\[E\d+\])/g;
  const parts: React.ReactNode[] = [];
  let lastIdx = 0;
  let match: RegExpExecArray | null;
  let partIdx = 0;

  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > lastIdx) {
      parts.push(text.slice(lastIdx, match.index));
    }
    const tok = match[0];
    const k = `${keyPrefix}-${partIdx++}`;
    if (tok.startsWith('**') && tok.endsWith('**')) {
      parts.push(
        <strong key={k} className="font-semibold text-ink">
          {tok.slice(2, -2)}
        </strong>,
      );
    } else if (tok.startsWith('*') && tok.endsWith('*') && tok.length > 2) {
      parts.push(
        <em key={k} className="italic">
          {tok.slice(1, -1)}
        </em>,
      );
    } else if (tok.startsWith('`') && tok.endsWith('`')) {
      parts.push(
        <code
          key={k}
          className="rounded border border-border bg-canvas px-1.5 py-0.5 font-mono text-[12px] text-ink"
        >
          {tok.slice(1, -1)}
        </code>,
      );
    } else if (tok.startsWith('[E') && tok.endsWith(']')) {
      const id = tok.slice(1, -1);
      const cit = citationById.get(id);
      if (cit && cit.file_path) {
        parts.push(
          <Link
            key={k}
            to={`/explorer?file=${encodeURIComponent(cit.file_path)}&line=${cit.start_line || 1}`}
            title={`${cit.file_path}:L${cit.start_line}`}
            className="mx-0.5 inline-flex items-center rounded border border-border bg-subtle px-1.5 py-0.5 font-mono text-[11px] font-medium text-accent hover:border-accent"
          >
            {cit.file_path.split('/').pop()}:{cit.start_line}
          </Link>,
        );
      } else {
        parts.push(
          <span
            key={k}
            className="mx-0.5 inline-flex items-center rounded border border-border bg-canvas px-1.5 py-0.5 font-mono text-[11px] text-muted"
          >
            {id}
          </span>,
        );
      }
    }
    lastIdx = match.index + tok.length;
  }

  if (lastIdx < text.length) {
    parts.push(text.slice(lastIdx));
  }
  return parts;
}

function isTableRow(line: string): boolean {
  const trimmed = line.trim();
  return trimmed.startsWith('|') && trimmed.endsWith('|') && trimmed.includes('|');
}

function isTableDivider(line: string): boolean {
  return /^\|[\s:-]+(\|[\s:-]+)+\|?$/.test(line.trim());
}

function splitTableCells(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .split('|')
    .map((c) => c.trim());
}

export function MarkdownAnswer({ content, citations = [] }: MarkdownAnswerProps) {
  const citationById = new Map<string, EvidenceCitation>();
  for (const c of citations) {
    if (c.evidence_id) citationById.set(c.evidence_id, c);
  }

  const segments = (content || '').split(/(```[\s\S]*?```)/g);

  return (
    <div className="space-y-3 text-sm leading-6 text-ink">
      {segments.map((seg, segIdx) => {
        if (seg.startsWith('```') && seg.endsWith('```')) {
          const inner = seg.slice(3, -3);
          const nl = inner.indexOf('\n');
          const lang = nl >= 0 ? inner.slice(0, nl).trim().toLowerCase() : '';
          const code = nl >= 0 ? inner.slice(nl + 1) : inner;
          const lines = code.replace(/\n$/, '').split(/\r?\n/);
          return (
            <pre
              key={`code-${segIdx}`}
              className="overflow-x-auto rounded-md border border-border bg-canvas p-3.5 font-mono text-xs leading-5 text-ink"
            >
              {lines.map((line, lIdx) => (
                <div key={lIdx}>
                  {lang === 'python' || lang === 'py' || !lang ? highlightPythonLine(line) : line}
                </div>
              ))}
            </pre>
          );
        }

        const rawLines = seg.split(/\r?\n/);
        const blocks: React.ReactNode[] = [];
        let i = 0;

        while (i < rawLines.length) {
          const line = rawLines[i];
          const trimmed = line.trim();

          if (!trimmed) {
            i += 1;
            continue;
          }

          // Headings
          const headingMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
          if (headingMatch) {
            const level = headingMatch[1].length;
            const headingText = headingMatch[2];
            const cls =
              level <= 2
                ? 'pt-2 text-base font-semibold text-ink'
                : 'pt-1.5 text-sm font-semibold text-ink';
            blocks.push(
              <div key={`h-${segIdx}-${i}`} className={cls}>
                {renderInline(headingText, citationById, `h-${segIdx}-${i}`)}
              </div>,
            );
            i += 1;
            continue;
          }

          // Markdown Table
          if (
            isTableRow(trimmed) &&
            i + 1 < rawLines.length &&
            isTableDivider(rawLines[i + 1])
          ) {
            const headers = splitTableCells(trimmed);
            i += 2;
            const rows: string[][] = [];
            while (i < rawLines.length && isTableRow(rawLines[i])) {
              rows.push(splitTableCells(rawLines[i]));
              i += 1;
            }
            blocks.push(
              <div key={`tbl-${segIdx}-${i}`} className="overflow-x-auto rounded-md border border-border">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-border bg-canvas text-muted">
                    <tr>
                      {headers.map((h, hIdx) => (
                        <th key={hIdx} className="px-3 py-2 font-semibold text-ink">
                          {renderInline(h, citationById, `th-${segIdx}-${i}-${hIdx}`)}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border bg-surface">
                    {rows.map((row, rIdx) => (
                      <tr key={rIdx}>
                        {row.map((cell, cIdx) => (
                          <td key={cIdx} className="px-3 py-2 text-ink">
                            {renderInline(cell, citationById, `td-${segIdx}-${rIdx}-${cIdx}`)}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>,
            );
            continue;
          }

          // Unordered list
          if (/^[-*]\s+/.test(trimmed)) {
            const items: string[] = [];
            while (i < rawLines.length && /^[-*]\s+/.test(rawLines[i].trim())) {
              items.push(rawLines[i].trim().replace(/^[-*]\s+/, ''));
              i += 1;
            }
            blocks.push(
              <ul key={`ul-${segIdx}-${i}`} className="list-disc space-y-1.5 pl-5">
                {items.map((item, idx) => (
                  <li key={idx}>{renderInline(item, citationById, `li-${segIdx}-${i}-${idx}`)}</li>
                ))}
              </ul>,
            );
            continue;
          }

          // Ordered list
          if (/^\d+\.\s+/.test(trimmed)) {
            const items: string[] = [];
            while (i < rawLines.length && /^\d+\.\s+/.test(rawLines[i].trim())) {
              items.push(rawLines[i].trim().replace(/^\d+\.\s+/, ''));
              i += 1;
            }
            blocks.push(
              <ol key={`ol-${segIdx}-${i}`} className="list-decimal space-y-1.5 pl-5">
                {items.map((item, idx) => (
                  <li key={idx}>{renderInline(item, citationById, `oi-${segIdx}-${i}-${idx}`)}</li>
                ))}
              </ol>,
            );
            continue;
          }

          // Paragraph (group consecutive plain lines)
          const paraLines: string[] = [];
          while (
            i < rawLines.length &&
            rawLines[i].trim() &&
            !/^(#{1,4})\s+/.test(rawLines[i].trim()) &&
            !/^[-*]\s+/.test(rawLines[i].trim()) &&
            !/^\d+\.\s+/.test(rawLines[i].trim()) &&
            !isTableRow(rawLines[i])
          ) {
            paraLines.push(rawLines[i].trim());
            i += 1;
          }
          blocks.push(
            <p key={`p-${segIdx}-${i}`}>
              {renderInline(paraLines.join(' '), citationById, `p-${segIdx}-${i}`)}
            </p>,
          );
        }

        return <React.Fragment key={`seg-${segIdx}`}>{blocks}</React.Fragment>;
      })}
    </div>
  );
}
