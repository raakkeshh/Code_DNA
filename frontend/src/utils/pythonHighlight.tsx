import React from 'react';

const KEYWORDS = new Set([
  'False',
  'None',
  'True',
  'and',
  'as',
  'assert',
  'async',
  'await',
  'break',
  'class',
  'continue',
  'def',
  'del',
  'elif',
  'else',
  'except',
  'finally',
  'for',
  'from',
  'global',
  'if',
  'import',
  'in',
  'is',
  'lambda',
  'nonlocal',
  'not',
  'or',
  'pass',
  'raise',
  'return',
  'try',
  'while',
  'with',
  'yield',
]);

const BUILTINS = new Set([
  'bool',
  'dict',
  'float',
  'int',
  'len',
  'list',
  'object',
  'print',
  'range',
  'set',
  'str',
  'tuple',
  'type',
  'self',
  'cls',
]);

const TOKEN_RE = /(#.*$)|("""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|\b(\d+(?:\.\d+)?)\b|\b([A-Za-z_][A-Za-z0-9_]*)\b/g;

/**
 * Safe, restrained Python syntax tokenizer rendering plain React spans.
 * Never injects HTML or executes analyzed code.
 */
export function highlightPythonLine(line: string): React.ReactNode {
  if (!line) return ' ';
  const nodes: React.ReactNode[] = [];
  let cursor = 0;
  TOKEN_RE.lastIndex = 0;

  let match: RegExpExecArray | null;
  while ((match = TOKEN_RE.exec(line)) !== null) {
    if (match.index > cursor) {
      nodes.push(line.slice(cursor, match.index));
    }
    const [full, commentTok, stringTok, numTok, identTok] = match;
    const key = `${match.index}-${full.length}`;
    if (commentTok) {
      nodes.push(
        <span key={key} className="text-[#7A878E] italic">
          {full}
        </span>,
      );
    } else if (stringTok) {
      nodes.push(
        <span key={key} className="text-[#2E6F52]">
          {full}
        </span>,
      );
    } else if (numTok) {
      nodes.push(
        <span key={key} className="text-[#9F671B]">
          {full}
        </span>,
      );
    } else if (identTok) {
      if (KEYWORDS.has(identTok)) {
        nodes.push(
          <span key={key} className="font-medium text-[#B86A4B]">
            {full}
          </span>,
        );
      } else if (BUILTINS.has(identTok)) {
        nodes.push(
          <span key={key} className="text-[#263C48]">
            {full}
          </span>,
        );
      } else {
        nodes.push(full);
      }
    }
    cursor = match.index + full.length;
  }
  if (cursor < line.length) {
    nodes.push(line.slice(cursor));
  }
  return nodes;
}
