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

/** How a script ran, in the words of the step and evidence cards: 「沙箱运行」 in jiuwenbox, 「本地运行」 otherwise; 「运行」 when not said. */
export function runLabel(mode: string | undefined): string {
  if (mode === 'jiuwenbox') return '沙箱运行';
  return mode ? '本地运行' : '运行';
}

export function seconds(ms: number | undefined): string {
  if (ms == null) return '';
  return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)} s`;
}

export function millis(ms: number | undefined): string {
  return ms == null ? '' : `${Math.round(ms)} ms`;
}

/** JSON on a few short lines, `{"a": 1, "b": 2,` then ` "c": 3}`, as in the drawer design. */
/** A value printed as JSON text (`'{"loss_rate":1.26}'`) as the object it is; anything else as it came. */
export function parsedJson(value: unknown): unknown {
  if (typeof value !== 'string') return value;
  const text = value.trim();
  if (!text.startsWith('{') && !text.startsWith('[')) return value;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return value;
  }
}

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

// ---- the publish card's change list ----------------------------------------------------------------------------

export type ChangeOp = 'add' | 'modify' | 'remove';

export interface ChangeRow {
  op: ChangeOp;
  /** entry type (object, operation, rule, metric, script), for the dot */
  type?: string;
  title: string;
  /** what changed, when it says more than the title */
  note?: string;
}

export const TYPE_NAMES: Record<string, string> = { object: '对象', operation: '操作', rule: '规则', metric: '指标', script: '脚本' };
const SINGULAR: Record<string, string> = { objects: 'object', operations: 'operation', rules: 'rule', metrics: 'metric', scripts: 'script' };
const COUNT_WORD: Record<string, string> = { rule: '条' };
const OPS: Record<string, ChangeOp> = { add: 'add', added: 'add', modify: 'modify', modified: 'modify', remove: 'remove', removed: 'remove' };

function entryRow(op: ChangeOp, raw: unknown): ChangeRow | null {
  if (!raw || typeof raw !== 'object') return null;
  const item = raw as Record<string, unknown>;
  const text = (key: string) => (typeof item[key] === 'string' ? (item[key] as string) : '');
  const type = SINGULAR[text('type') || text('kind')] || text('type') || text('kind') || undefined;
  const title = text('title') || text('name') || text('key');
  if (!title) return null;
  // the modeling adapter's summary is often just 「修改「名字」」: no more than the title
  const summary = text('summary');
  const note = summary && !/^修改「[^」]*」$/.test(summary) ? summary : undefined;
  return { op: OPS[text('op')] ?? op, type, title, note };
}

/**
 * The publish card's `changes` as rows: a list of `{op, type, key, title, summary}` (the item shape of a version
 * diff, ontology-package/v1 §7), or, from an older onto-hub, the modeling event's `{added, modified, removed}` with
 * `added` counted per type (one row per type).
 */
export function changeRows(changes: unknown): ChangeRow[] {
  const rows = (op: ChangeOp, list: unknown) => (Array.isArray(list) ? list.map((item) => entryRow(op, item)).filter((r): r is ChangeRow => r != null) : []);
  if (Array.isArray(changes)) return rows('modify', changes);
  if (!changes || typeof changes !== 'object') return [];
  const c = changes as Record<string, unknown>;
  const added = Object.entries((c.added as Record<string, unknown>) || {})
    .filter(([, n]) => typeof n === 'number' && n > 0)
    .map(([key, n]) => {
      const type = SINGULAR[key] || key;
      return { op: 'add' as const, type, title: `${n} ${COUNT_WORD[type] || '个'}${TYPE_NAMES[type] || key}` };
    });
  return [...added, ...rows('modify', c.modified), ...rows('remove', c.removed)];
}
