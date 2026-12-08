// Small display helpers shared by every tab.

import type { EntryType, PackageSummary } from '../api/types.ts';

const pad = (n: number) => String(n).padStart(2, '0');

export function mmdd(iso: string | null | undefined): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

export function hhmm(iso: string | null | undefined): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

// "两个候选字段"、"三张表": small counts read better as Chinese numerals
const CN = ['零', '一', '两', '三', '四', '五', '六', '七', '八', '九', '十'];
export function cnCount(n: number): string {
  return Number.isInteger(n) && n >= 0 && n <= 10 ? CN[n] : String(n);
}

export type FileKind = 'pdf' | 'doc' | 'xls' | 'ppt' | 'md' | 'web' | 'py' | 'json' | 'yaml' | 'sql';
const EXT: Record<string, FileKind> = {
  pdf: 'pdf', doc: 'doc', docx: 'doc', xls: 'xls', xlsx: 'xls', csv: 'xls', ppt: 'ppt', pptx: 'ppt',
  md: 'md', markdown: 'md', txt: 'md', html: 'web', htm: 'web', py: 'py', json: 'json', yaml: 'yaml', yml: 'yaml',
  sql: 'sql', cypher: 'json',
};
export function fileKind(name: string | null | undefined, fallback: FileKind = 'md'): FileKind {
  const m = /\.([a-z0-9]+)$/i.exec(name ?? '');
  return (m && EXT[m[1].toLowerCase()]) || fallback;
}

export function formatSize(bytes: number | undefined): string {
  if (bytes == null) return '';
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

// contracts ontology-package/v1 §1.1: a mapping revision bumps the patch number
export function nextRevision(version: string): string {
  const parts = version.split('.').map((p) => Number.parseInt(p, 10));
  if (parts.length !== 3 || parts.some((p) => Number.isNaN(p))) return version;
  return `${parts[0]}.${parts[1]}.${parts[2] + 1}`;
}

// a building package shows the version it builds on, without the patch number ("v0.3")
export function shortVersion(version: string): string {
  return version.replace(/\.0$/, '');
}

export const TYPE_LABEL: Record<EntryType, string> = { object: '对象', operation: '操作', rule: '规则', metric: '指标', script: '脚本' };
// colour class suffix used by .c-*, .tp.* and the legend
export const TYPE_CLS: Record<EntryType, string> = { object: 'obj', operation: 'op', rule: 'rule', metric: 'met', script: '' };
export const TYPE_DIR: Record<EntryType, string> = { object: 'objects', operation: 'operations', rule: 'rules', metric: 'metrics', script: 'scripts' };

/** The modeling request for an entry without a source: which entry, what to do, what not to touch. */
export function provenancePrompt(entry: { type: EntryType; title: string; path?: string | null }): string {
  const path = entry.path || `${TYPE_DIR[entry.type]}/${entry.title}.md`;
  return `给${TYPE_LABEL[entry.type]}「${entry.title}」（${path}）补出处：在资料里找到能支撑它的原文，写进这一条的出处。只补出处，不改别的内容；资料里找不到就告诉我。`;
}

export function entryType(id: string): EntryType {
  const t = id.split(':', 1)[0];
  return (['object', 'operation', 'rule', 'metric', 'script'] as string[]).includes(t) ? (t as EntryType) : 'object';
}

export function entryKey(id: string): string {
  const i = id.indexOf(':');
  return i < 0 ? id : id.slice(i + 1);
}

// the coloured letter tile of a package in the tree
const TILE = ['b', 'c', 'a', 'd'];
export function packageTile(index: number): string {
  return TILE[index % TILE.length];
}
export function firstChar(name: string): string {
  return Array.from(name.trim())[0] ?? '?';
}

export function packageMeta(p: PackageSummary, all: PackageSummary[]): string {
  if (p.extends) {
    const base = all.find((x) => x.id === p.extends?.package_id);
    return `扩展自 ${base?.name ?? p.extends.package_id}`;
  }
  const c = p.counts ?? {};
  return `${c.objects ?? 0} 对象 · ${c.operations ?? 0} 操作`;
}

export function totalEntries(c: Partial<Record<string, number>> | null | undefined): number {
  if (!c) return 0;
  return (c.objects ?? 0) + (c.operations ?? 0) + (c.rules ?? 0) + (c.metrics ?? 0) + (c.scripts ?? 0);
}

// "3 号站 · 11-29" style sample descriptions are the server's; locate strings are ours
export function pageLabel(doc: { page?: number | null; locator?: string | null }): string {
  if (doc.page != null) return `第 ${doc.page} 页`;
  return doc.locator ?? '';
}
