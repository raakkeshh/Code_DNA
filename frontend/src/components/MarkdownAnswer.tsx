import React from 'react';
import { Link } from 'react-router-dom';
import type { EvidenceCitation } from '../types/api';
import { highlightPythonLine } from '../utils/pythonHighlight';

interface MarkdownAnswerProps {
  content: string;
  citations?: EvidenceCitation[];
}

function stripThinkingBlocks(raw: string): string {
  // Remove completed <think>...</think> blocks and any trailing unclosed <think>... during streaming.
  return (raw || '')
    .replace(/<think>[\s\S]*?<\/think>/gi, '')
    .replace(/<think>[\s\S]*$/gi, '')
    .trimStart();
}

function isSafeExternalHref(url: string): boolean {
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:';
  } catch {
    return false;
  }
}

function renderInline(
  text: string,
  citationById: Map<string, EvidenceCitation>,
  keyPrefix: string,
  depth = 0,
): React.ReactNode[] {
  const tokenRe =
    /(\*\*[^*]+\*\*|(?<![\w])_[^_\n]+_(?![\w])|\*[^*\n]+\*|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^\s)]+\)|\[E\d+\])/g;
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
    if (tok.startsWith('**') && tok.endsWith('**') && tok.length > 4) {
      const inner = tok.slice(2, -2);
      parts.push(
        <strong key={k} className="font-semibold text-ink">
          {depth < 2 ? renderInline(inner, citationById, `${k}-b`, depth + 1) : inner}
        </strong>,
      );
    } else if (
      ((tok.startsWith('*') && tok.endsWith('*')) || (tok.startsWith('_') && tok.endsWith('_'))) &&
      tok.length > 2
    ) {
      const inner = tok.slice(1, -1);
      parts.push(
        <em key={k} className="italic">
          {depth < 2 ? renderInline(inner, citationById, `${k}-i`, depth + 1) : inner}
        </em>,
      );
    } else if (tok.startsWith('`') && tok.endsWith('`') && tok.length > 2) {
      parts.push(
        <code
          key={k}
          className="rounded border border-border bg-canvas px-1.5 py-0.5 font-mono text-[12px] text-ink"
        >
          {tok.slice(1, -1)}
        </code>,
      );
    } else if (tok.startsWith('[') && tok.includes('](') && tok.endsWith(')')) {
      const linkMatch = tok.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
      if (linkMatch && isSafeExternalHref(linkMatch[2])) {
        parts.push(
          <a
            key={k}
            href={linkMatch[2]}
            target="_blank"
            rel="noopener noreferrer"
            className="text-accent underline underline-offset-2 hover:text-accent-hover"
          >
            {linkMatch[1]}
          </a>,
        );
      } else {
        parts.push(tok);
      }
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

interface MarkdownSegment {
  kind: 'text' | 'code';
  content: string;
  lang?: string;
}

function splitCodeSegments(raw: string): MarkdownSegment[] {
  const segments: MarkdownSegment[] = [];
  const fenceRe = /```([a-zA-Z0-9_+-]*)[ \t]*\r?\n?/g;
  let pos = 0;

  while (pos < raw.length) {
    fenceRe.lastIndex = pos;
    const open = fenceRe.exec(raw);
    if (!open) {
      segments.push({ kind: 'text', content: raw.slice(pos) });
      break;
    }
    if (open.index > pos) {
      segments.push({ kind: 'text', content: raw.slice(pos, open.index) });
    }
    const lang = (open[1] || '').trim().toLowerCase();
    const codeStart = open.index + open[0].length;
    const closeIdx = raw.indexOf('```', codeStart);
    if (closeIdx === -1) {
      // Unclosed trailing fence while streaming
      segments.push({ kind: 'code', content: raw.slice(codeStart), lang });
      break;
    }
    segments.push({ kind: 'code', content: raw.slice(codeStart, closeIdx), lang });
    pos = closeIdx + 3;
  }

  return segments;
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

  const cleaned = stripThinkingBlocks(content);
  const segments = splitCodeSegments(cleaned);

  return (
    <div className="space-y-3 text-sm leading-6 text-ink">
      {segments.map((seg, segIdx) => {
        if (seg.kind === 'code') {
          const lang = seg.lang || '';
          const lines = seg.content.replace(/\n$/, '').split(/\r?\n/);
          return (
            <div
              key={`code-${segIdx}`}
              className="overflow-hidden rounded-md border border-border bg-canvas"
            >
              {lang && (
                <div className="border-b border-border bg-subtle/40 px-3 py-1 font-mono text-[11px] uppercase tracking-wider text-muted">
                  {lang}
                </div>
              )}
              <pre className="overflow-x-auto p-3.5 font-mono text-xs leading-5 text-ink">
                {lines.map((line, lIdx) => (
                  <div key={lIdx}>
                    {lang === 'python' || lang === 'py' || !lang ? highlightPythonLine(line) : line}
                  </div>
                ))}
              </pre>
            </div>
          );
        }

        const rawLines = seg.content.split(/\r?\n/);
        const blocks: React.ReactNode[] = [];
        let i = 0;

        while (i < rawLines.length) {
          const line = rawLines[i];
          const trimmed = line.trim();

          if (!trimmed) {
            i += 1;
            continue;
          }

          // Horizontal rule
          if (/^([-*_])\1{2,}$/.test(trimmed)) {
            blocks.push(<hr key={`hr-${segIdx}-${i}`} className="border-border" />);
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

          // Blockquote
          if (trimmed.startsWith('>')) {
            const quoteLines: string[] = [];
            while (i < rawLines.length && rawLines[i].trim().startsWith('>')) {
              quoteLines.push(rawLines[i].trim().replace(/^>\s?/, ''));
              i += 1;
            }
            blocks.push(
              <blockquote
                key={`bq-${segIdx}-${i}`}
                className="border-l-2 border-accent/60 bg-canvas/60 px-3 py-1.5 text-sm text-muted"
              >
                {renderInline(quoteLines.join(' '), citationById, `bq-${segIdx}-${i}`)}
              </blockquote>,
            );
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
            !/^([-*_])\1{2,}$/.test(rawLines[i].trim()) &&
            !rawLines[i].trim().startsWith('>') &&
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
