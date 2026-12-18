import React from 'react';
import { Link } from 'react-router-dom';
import type { EvidenceCitation } from '../types/api';
import { highlightPythonLine } from '../utils/pythonHighlight';

interface MarkdownAnswerProps {
  content: string;
  citations?: EvidenceCitation[];
}

function stripThinkingBlocks(raw: string): string {
  // Linear string scan removes completed <think>...</think> blocks and any trailing unclosed <think>.
  const text = raw || '';
  const lower = text.toLowerCase();
  const out: string[] = [];
  let pos = 0;

  while (pos < text.length) {
    const start = lower.indexOf('<think>', pos);
    if (start === -1) {
      out.push(text.slice(pos));
      break;
    }
    if (start > pos) {
      out.push(text.slice(pos, start));
    }
    const end = lower.indexOf('</think>', start + 7);
    if (end === -1) {
      // Unclosed trailing <think> block during partial output
      break;
    }
    pos = end + 8;
  }

  return out.join('').trimStart();
}

function isSafeExternalHref(url: string): boolean {
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:';
  } catch {
    return false;
  }
}

function isWordChar(ch: string): boolean {
  if (!ch) return false;
  const code = ch.charCodeAt(0);
  return (
    (code >= 48 && code <= 57) ||
    (code >= 65 && code <= 90) ||
    (code >= 97 && code <= 122) ||
    code === 95
  );
}

/**
 * Single-pass linear-time inline Markdown scanner.
 * Guarantees forward cursor progress on every iteration and treats incomplete tokens
 * (e.g. `[E3`, `**bold`, `[label](https://...`) safely as plain text.
 */
function renderInline(
  text: string,
  citationById: Map<string, EvidenceCitation>,
  keyPrefix: string,
  depth = 0,
): React.ReactNode[] {
  if (!text) return [];
  const parts: React.ReactNode[] = [];
  const len = text.length;
  let pos = 0;
  let plainStart = 0;
  let partIdx = 0;

  const flushPlain = (endIdx: number) => {
    if (endIdx > plainStart) {
      parts.push(text.slice(plainStart, endIdx));
    }
  };

  while (pos < len) {
    const startPos = pos;
    const ch = text[pos];

    // 1. Inline code: `code` (same line, non-empty)
    if (ch === '`') {
      const nl = text.indexOf('\n', pos + 1);
      const close = text.indexOf('`', pos + 1);
      if (close !== -1 && (nl === -1 || close < nl) && close > pos + 1) {
        flushPlain(pos);
        parts.push(
          <code
            key={`${keyPrefix}-${partIdx++}`}
            className="rounded border border-border bg-canvas px-1.5 py-0.5 font-mono text-[12px] text-ink"
          >
            {text.slice(pos + 1, close)}
          </code>,
        );
        pos = close + 1;
        plainStart = pos;
        continue;
      }
      pos += 1;
      continue;
    }

    // 2. Bold (**...**) or italic (*...*)
    if (ch === '*') {
      if (pos + 1 < len && text[pos + 1] === '*') {
        const nl = text.indexOf('\n', pos + 2);
        const close = text.indexOf('**', pos + 2);
        if (close !== -1 && (nl === -1 || close < nl) && close > pos + 2) {
          flushPlain(pos);
          const inner = text.slice(pos + 2, close);
          const k = `${keyPrefix}-${partIdx++}`;
          parts.push(
            <strong key={k} className="font-semibold text-ink">
              {depth < 2 ? renderInline(inner, citationById, `${k}-b`, depth + 1) : inner}
            </strong>,
          );
          pos = close + 2;
          plainStart = pos;
          continue;
        }
        // Incomplete `**` -> emit as plain text cleanly
        pos += 2;
        continue;
      }

      const nl = text.indexOf('\n', pos + 1);
      const close = text.indexOf('*', pos + 1);
      if (close !== -1 && (nl === -1 || close < nl) && close > pos + 1) {
        flushPlain(pos);
        const inner = text.slice(pos + 1, close);
        const k = `${keyPrefix}-${partIdx++}`;
        parts.push(
          <em key={k} className="italic">
            {depth < 2 ? renderInline(inner, citationById, `${k}-i`, depth + 1) : inner}
          </em>,
        );
        pos = close + 1;
        plainStart = pos;
        continue;
      }
      pos += 1;
      continue;
    }

    // 3. Underscore italic (_..._) respecting identifier word boundaries
    if (ch === '_' && (pos === 0 || !isWordChar(text[pos - 1]))) {
      const nl = text.indexOf('\n', pos + 1);
      const limit = nl === -1 ? len : nl;
      let close = text.indexOf('_', pos + 1);
      while (close !== -1 && close < limit) {
        const afterChar = close + 1 < len ? text[close + 1] : '';
        if (close > pos + 1 && !isWordChar(afterChar)) {
          break;
        }
        close = text.indexOf('_', close + 1);
      }
      if (close !== -1 && close < limit && close > pos + 1) {
        flushPlain(pos);
        const inner = text.slice(pos + 1, close);
        const k = `${keyPrefix}-${partIdx++}`;
        parts.push(
          <em key={k} className="italic">
            {depth < 2 ? renderInline(inner, citationById, `${k}-u`, depth + 1) : inner}
          </em>,
        );
        pos = close + 1;
        plainStart = pos;
        continue;
      }
      pos += 1;
      continue;
    }

    // 4. Evidence citations [E1] or safe external links [label](https://...)
    if (ch === '[') {
      const nl = text.indexOf('\n', pos + 1);
      const closeBracket = text.indexOf(']', pos + 1);
      if (closeBracket !== -1 && (nl === -1 || closeBracket < nl)) {
        const bracketInner = text.slice(pos + 1, closeBracket);

        // Exact completed citation token `[E<digits>]`
        if (/^E\d+$/.test(bracketInner)) {
          flushPlain(pos);
          const k = `${keyPrefix}-${partIdx++}`;
          const cit = citationById.get(bracketInner);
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
                {bracketInner}
              </span>,
            );
          }
          pos = closeBracket + 1;
          plainStart = pos;
          continue;
        }

        // Completed Markdown link `[label](https://...)`
        if (closeBracket + 1 < len && text[closeBracket + 1] === '(' && bracketInner.length > 0) {
          const closeParen = text.indexOf(')', closeBracket + 2);
          if (closeParen !== -1 && (nl === -1 || closeParen < nl)) {
            const href = text.slice(closeBracket + 2, closeParen).trim();
            if (!/\s/.test(href) && isSafeExternalHref(href)) {
              flushPlain(pos);
              parts.push(
                <a
                  key={`${keyPrefix}-${partIdx++}`}
                  href={href}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-accent underline underline-offset-2 hover:text-accent-hover"
                >
                  {bracketInner}
                </a>,
              );
              pos = closeParen + 1;
              plainStart = pos;
              continue;
            }
          }
        }
      }
      // Incomplete `[E3`, `[label](https://...`, or plain `[` -> leave as plain text
      pos += 1;
      continue;
    }

    // Advance straight to next potential marker character in one indexOf jump where possible
    pos += 1;
    // Defensive invariant
    if (pos <= startPos) {
      pos = startPos + 1;
    }
  }

  flushPlain(len);
  return parts;
}

interface MarkdownSegment {
  kind: 'text' | 'code';
  content: string;
  lang?: string;
}

function splitCodeSegments(raw: string): MarkdownSegment[] {
  const segments: MarkdownSegment[] = [];
  let pos = 0;

  while (pos < raw.length) {
    const startPos = pos;
    const openIdx = raw.indexOf('```', pos);
    if (openIdx === -1) {
      segments.push({ kind: 'text', content: raw.slice(pos) });
      break;
    }
    if (openIdx > pos) {
      segments.push({ kind: 'text', content: raw.slice(pos, openIdx) });
    }
    const afterTicks = openIdx + 3;
    const nlIdx = raw.indexOf('\n', afterTicks);
    const firstLine = (nlIdx === -1 ? raw.slice(afterTicks) : raw.slice(afterTicks, nlIdx)).replace(/\r$/, '');
    const validLang = /^[a-zA-Z0-9_+-]{0,30}$/.test(firstLine.trim());
    const lang = validLang ? firstLine.trim().toLowerCase() : '';
    const codeStart =
      nlIdx !== -1 && validLang ? nlIdx + 1 : afterTicks;

    const closeIdx = raw.indexOf('```', codeStart);
    if (closeIdx === -1) {
      segments.push({ kind: 'code', content: raw.slice(codeStart), lang });
      break;
    }
    segments.push({ kind: 'code', content: raw.slice(codeStart, closeIdx), lang });
    pos = Math.max(startPos + 1, closeIdx + 3);
  }

  return segments;
}

function isTableRow(line: string): boolean {
  const trimmed = line.trim();
  return trimmed.startsWith('|') && trimmed.endsWith('|') && trimmed.length >= 2;
}

function isTableDivider(line: string): boolean {
  const trimmed = line.trim();
  if (!trimmed.startsWith('|')) return false;
  const cells = trimmed
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .split('|')
    .map((c) => c.trim());
  return cells.length >= 2 && cells.every((c) => /^:?-+:?$/.test(c));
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
          const loopStartI = i;
          const trimmed = rawLines[i].trim();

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

          // Markdown Table (complete header + divider)
          const startsCompleteTable = (idx: number) =>
            idx + 1 < rawLines.length &&
            isTableRow(rawLines[idx]) &&
            isTableDivider(rawLines[idx + 1]);

          if (startsCompleteTable(i)) {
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

          // Paragraph: always consume at least the current line so progress is strictly guaranteed
          // even on incomplete table rows (`| col |`), incomplete headings, etc.
          const paraLines: string[] = [trimmed];
          i += 1;
          while (
            i < rawLines.length &&
            rawLines[i].trim() &&
            !/^(#{1,4})\s+.+$/.test(rawLines[i].trim()) &&
            !/^[-*]\s+/.test(rawLines[i].trim()) &&
            !/^\d+\.\s+/.test(rawLines[i].trim()) &&
            !/^([-*_])\1{2,}$/.test(rawLines[i].trim()) &&
            !rawLines[i].trim().startsWith('>') &&
            !startsCompleteTable(i)
          ) {
            paraLines.push(rawLines[i].trim());
            i += 1;
          }
          blocks.push(
            <p key={`p-${segIdx}-${loopStartI}`}>
              {renderInline(paraLines.join(' '), citationById, `p-${segIdx}-${loopStartI}`)}
            </p>,
          );

          if (i <= loopStartI) {
            i = loopStartI + 1;
          }
        }

        return <React.Fragment key={`seg-${segIdx}`}>{blocks}</React.Fragment>;
      })}
    </div>
  );
}
