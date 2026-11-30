// Text shaping shared by the cards and the drawer.
import type { Provenance } from './types';

const EXTENSIONS: Record<string, string> = {
  pdf: 'pdf', doc: 'doc', docx: 'doc', xls: 'xls', xlsx: 'xls', csv: 'xls', ppt: 'ppt', pptx: 'ppt',
  md: 'md', txt: 'md', py: 'py', json: 'json', yaml: 'yaml', yml: 'yaml', sql: 'sql', html: 'web', htm: 'web',
};

export function fileKind(name: string | undefined): string {
  const ext = (name || '').split('.').pop()?.toLowerCase() || '';
  return EXTENSIONS[ext] || 'md';
}

export function baseName(path: string | undefined): string {
  const parts = (path || '').split('/');
  return parts[parts.length - 1] || '';
}

export function dirName(path: string | undefined): string {
  const parts = (path || '').split('/');
  return parts.length > 1 ? `${parts.slice(0, -1).join('/')}/` : '';
}

/** A document title as the cards show it: no extension, no trailing edition note in brackets. */
export function shortTitle(title: string | undefined): string {
  let text = (title || '').trim().replace(/\.[A-Za-z0-9]{1,5}$/, '');
  text = text.replace(/\s*[（(][^（）()]*[）)]\s*$/, '');
  return text || (title || '');
}

/** 「一次网运行调度规程 · 第 13 页」 */
export function provenanceLabel(cite: Provenance | undefined): string {
  const doc = cite?.doc;
  if (!doc) return '';
  const where = doc.page ? `第 ${doc.page} 页` : doc.locator || '';
  return [shortTitle(doc.title), where].filter(Boolean).join(' · ');
}

export function seconds(ms: number | undefined): string {
  if (ms == null) return '';
  return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)} s`;
}

export function millis(ms: number | undefined): string {
  return ms == null ? '' : `${Math.round(ms)} ms`;
}

/** JSON on a few short lines, `{"a": 1, "b": 2,` then ` "c": 3}`, as in the drawer design. */
export function compactJson(value: unknown, width = 44): string {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return JSON.stringify(value, null, 1) ?? '';
  const items = Object.entries(value as Record<string, unknown>).map(([k, v]) => `${JSON.stringify(k)}: ${JSON.stringify(v)}`);
  if (items.length === 0) return '{}';
  const lines: string[] = [];
  let line = '{';
  items.forEach((item, index) => {
    const piece = index === items.length - 1 ? `${item}}` : `${item},`;
    const joined = line === '{' || line === ' ' ? `${line}${piece}` : `${line} ${piece}`;
    if (joined.length > width && line !== '{' && line !== ' ') {
      lines.push(line);
      line = ` ${piece}`;
    } else {
      line = joined;
    }
  });
  lines.push(line);
  return lines.join('\n');
}

const KEYWORDS = new Set([
  'SELECT', 'FROM', 'WHERE', 'AND', 'OR', 'NOT', 'IN', 'IS', 'NULL', 'GROUP', 'BY', 'ORDER', 'AS', 'JOIN', 'LEFT',
  'INNER', 'ON', 'LIMIT', 'HAVING', 'DISTINCT', 'CASE', 'WHEN', 'THEN', 'ELSE', 'END', 'ASC', 'DESC',
  'MATCH', 'OPTIONAL', 'RETURN', 'WITH', 'UNWIND',
  'avg', 'sum', 'count', 'min', 'max', 'date_trunc', 'round', 'coalesce',
  'def', 'return', 'import', 'from', 'if', 'else', 'elif', 'for', 'in', 'and', 'or', 'not', 'None', 'True', 'False',
]);

export interface Token {
  text: string;
  kind: '' | 'k' | 's';
}

/** Strings and keywords of SQL, Cypher or Python, for the drawer's code blocks. */
export function highlight(source: string): Token[] {
  const tokens: Token[] = [];
  const pattern = /('[^'\n]*'|"[^"\n]*")|([A-Za-z_][A-Za-z0-9_]*)/g;
  let last = 0;
  for (const match of source.matchAll(pattern)) {
    const index = match.index ?? 0;
    if (index > last) tokens.push({ text: source.slice(last, index), kind: '' });
    if (match[1]) tokens.push({ text: match[1], kind: 's' });
    else tokens.push({ text: match[2], kind: KEYWORDS.has(match[2]) ? 'k' : '' });
    last = index + match[0].length;
  }
  if (last < source.length) tokens.push({ text: source.slice(last), kind: '' });
  return mergePlain(tokens);
}

function mergePlain(tokens: Token[]): Token[] {
  const out: Token[] = [];
  for (const token of tokens) {
    const previous = out[out.length - 1];
    if (previous && previous.kind === '' && token.kind === '') previous.text += token.text;
    else out.push({ ...token });
  }
  return out;
}

/** `makeup_flow` in a log line shows as code, everything else as text. */
export function codeSpans(text: string): Array<{ text: string; code: boolean }> {
  return text.split(/`([^`]*)`/).map((part, index) => ({ text: part, code: index % 2 === 1 })).filter((p) => p.text);
}
