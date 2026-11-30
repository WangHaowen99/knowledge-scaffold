// Aggregated lineage (ontology-package/v1 §6) laid out in a fixed 616 x 668 space:
// sources on the left, entry blocks by type on the right, one grey bundle per
// (source group, entry type) whose width grows with the number of links, and blue
// lines from the selected entry's own sources to it.

import type { EntryType, Lineage, LineageEntryRow, Provenance } from '../api/types.ts';

import { entryType, fileKind, type FileKind } from './format.ts';

export const X1 = 262;
export const X2 = 392;
const SPACE_TOP = 30;
const SPACE_BOTTOM = 620;
const HEADER = 40;
const ROW = 30;
const SHOWN = 3;

export type LeftItem =
  | { kind: 'group'; id: string; groupKind: 'kb' | 'upload' | 'connector'; name: string; count: number; unit: string; top: number; collapsed: boolean; first: boolean }
  | { kind: 'doc'; id: string; title: string; file: FileKind; center: number }
  | { kind: 'rest'; groupId: string; count: number; top: number };

export type Block = {
  key: string; // entry type, or 'none' for the no-provenance block
  type: EntryType | 'none';
  count: number;
  top: number;
  height: number;
  rows: LineageEntryRow[];
  more: number;
  expanded: boolean;
};

export type Curve = { x1: number; y1: number; x2: number; y2: number; width: number; color: string; dashed: boolean; selected: boolean };

export type LineageLayout = { left: LeftItem[]; blocks: Block[]; curves: Curve[] };

// a document drawn as its own row on the left
export type DocRef = { id: string; title: string; kind: 'kb' | 'upload' | 'table' };

export type LineageInput = {
  data: Lineage;
  docs: DocRef[]; // 按条目: the selected entry's sources; 按资料: the selected document
  targets: string[]; // entries the blue lines go to
  expanded: EntryType[]; // type blocks that list entries
  onlyMissing: boolean; // the 无出处 filter
};

export function docsOf(sources: Provenance[]): DocRef[] {
  const seen = new Set<string>();
  const out: DocRef[] = [];
  for (const p of sources) {
    const id = p.doc.doc_id ?? p.doc.title;
    if (seen.has(id)) continue;
    seen.add(id);
    out.push({ id, title: p.doc.title, kind: p.doc.kind });
  }
  return out;
}

function groupOfDoc(data: Lineage, d: DocRef): number {
  const byId = data.sources.findIndex((g) => g.items.some((it) => it.id === d.id));
  if (byId >= 0) return byId;
  const byTitle = data.sources.findIndex((g) => g.items.some((it) => it.title === d.title));
  if (byTitle >= 0) return byTitle;
  const kind = d.kind === 'table' ? 'connector' : d.kind;
  const byKind = data.sources.findIndex((g) => g.kind === kind);
  return byKind >= 0 ? byKind : 0;
}

// the first rows of a block, with the targets made visible (a single target takes the last slot)
function shownRows(rows: LineageEntryRow[], targets: string[]): LineageEntryRow[] {
  const head = rows.slice(0, SHOWN);
  const wanted = rows.filter((r) => targets.includes(r.id) && !head.includes(r));
  for (let i = 0; i < wanted.length && i < head.length; i += 1) head[head.length - 1 - i] = wanted[i];
  return head;
}

export function bundleWidth(count: number, max: number): number {
  if (count <= 0 || max <= 0) return 0;
  return Math.max(2, Math.min(9, Math.round(2 + (7 * count) / max)));
}

export function layoutLineage(input: LineageInput): LineageLayout {
  const { data, targets } = input;
  const docs = input.docs;
  const docGroup = docs.map((d) => groupOfDoc(data, d));

  // ---- left column ----
  const left: LeftItem[] = [];
  const origin = new Map<string, number>(); // group id -> y where its bundles start
  let cursor = 35; // centre of the first header
  data.sources.forEach((g, gi) => {
    const mine = docs.filter((_, i) => docGroup[i] === gi);
    const first = gi === 0;
    const expanded = first || mine.length > 0;
    const count = g.kind === 'connector' ? g.tables ?? g.items.length : g.documents ?? g.items.length;
    const unit = g.kind === 'connector' ? '张表' : '份';
    const center = first ? cursor : Math.max(cursor + 64, 268 + (gi - 1) * 64);
    left.push({ kind: 'group', id: g.id, groupKind: g.kind, name: g.name, count, unit, top: center - 13, collapsed: !expanded, first });
    if (!expanded) {
      origin.set(g.id, center);
      cursor = center;
      return;
    }
    mine.forEach((d, i) => left.push({ kind: 'doc', id: d.id, title: d.title, file: fileKind(d.title, 'pdf'), center: center + 39 + i * 36 }));
    const restCenter = center + 39 + mine.length * 36 + 14;
    left.push({ kind: 'rest', groupId: g.id, count: Math.max(0, count - mine.length), top: restCenter - 13 });
    origin.set(g.id, restCenter);
    cursor = restCenter;
  });

  // ---- right column ----
  const groups: { key: string; type: EntryType | 'none'; count: number; rows: LineageEntryRow[]; expanded: boolean }[] = [];
  for (const eg of data.entries) {
    const expanded = input.expanded.includes(eg.type);
    groups.push({ key: eg.type, type: eg.type, count: eg.count, rows: expanded ? shownRows(eg.entries, targets) : [], expanded });
  }
  if (data.no_provenance.count > 0) {
    groups.push({ key: 'none', type: 'none', count: data.no_provenance.count, rows: shownRows(data.no_provenance.entries, targets), expanded: true });
  }
  const heights = groups.map((g) => HEADER + 2 + (g.expanded ? (g.rows.length + (g.count > g.rows.length ? 1 : 0)) * ROW : 0));
  const total = heights.reduce((a, b) => a + b, 0);
  const gap = groups.length > 1 ? Math.max(12, (SPACE_BOTTOM - SPACE_TOP - total) / (groups.length - 1)) : 0;
  let top = SPACE_TOP;
  const blocks: Block[] = groups.map((g, i) => {
    const b: Block = { ...g, top: Math.round(top), height: heights[i], more: Math.max(0, g.count - g.rows.length) };
    top += heights[i] + gap;
    return b;
  });

  const rowCenter = (entryId: string): number | null => {
    for (const b of blocks) {
      const i = b.rows.findIndex((r) => r.id === entryId);
      if (i >= 0) return b.top + HEADER + i * ROW + 15;
    }
    const t = entryType(entryId);
    const b = blocks.find((x) => x.type === t);
    return b ? b.top + 20 : null;
  };

  // ---- bundles: links counted per (source group, entry type) ----
  const curves: Curve[] = [];
  if (!input.onlyMissing) {
    const docToGroup = new Map<string, number>();
    data.sources.forEach((g, gi) => g.items.forEach((it) => docToGroup.set(it.id, gi)));
    const counts = new Map<string, number>();
    for (const l of data.links) {
      const gi = docToGroup.get(l.source_doc);
      if (gi === undefined) continue;
      const k = `${gi}|${entryType(l.entry_id)}`;
      counts.set(k, (counts.get(k) ?? 0) + 1);
    }
    const max = Math.max(0, ...counts.values());
    const arrivals = new Map<string, number>();
    data.sources.forEach((g, gi) => {
      const y1 = origin.get(g.id);
      if (y1 === undefined) return;
      for (const b of blocks) {
        if (b.type === 'none') continue;
        const n = counts.get(`${gi}|${b.type}`) ?? 0;
        if (!n) continue;
        const k = arrivals.get(b.key) ?? 0;
        arrivals.set(b.key, k + 1);
        const isData = g.kind === 'connector';
        curves.push({
          x1: X1, y1, x2: X2, y2: b.top + 20 + k * 6,
          width: isData ? 3 : bundleWidth(n, max),
          color: isData ? '#cfe3d8' : '#ececf1',
          dashed: isData,
          selected: false,
        });
      }
    });
  }
  const linked = new Set(data.links.map((l) => `${l.source_doc}|${l.entry_id}`));
  for (const target of targets) {
    const y2 = rowCenter(target);
    if (y2 === null) continue;
    for (const item of left) {
      // one target: every listed doc is its source; several targets: only real links
      const isLink = targets.length === 1 || linked.has(`${item.kind === 'doc' ? item.id : ''}|${target}`);
      if (item.kind === 'doc' && isLink) curves.push({ x1: X1, y1: item.center, x2: X2, y2, width: 2.2, color: '#2563eb', dashed: false, selected: true });
    }
  }
  return { left, blocks, curves };
}

export function curvePath(c: Curve): string {
  return `M${c.x1} ${c.y1} C${c.x1 + 60} ${c.y1} ${c.x2 - 60} ${c.y2} ${c.x2} ${c.y2}`;
}
