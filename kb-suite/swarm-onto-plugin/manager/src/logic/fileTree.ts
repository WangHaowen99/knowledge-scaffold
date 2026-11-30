// The package file tree (ontology-package/v1 §5 `files`) folded to fit its panel:
// the first open folder takes the room that is left, other open folders show two
// files and a "另 N 个" row, and the selected file is always visible.

import type { FileNode } from '../api/types.ts';

export type Row =
  | { kind: 'file'; path: string; name: string; depth: number }
  | { kind: 'dir'; path: string; name: string; depth: number; count: number; open: boolean }
  | { kind: 'more'; path: string; depth: number; hidden: number };

const basename = (p: string) => p.split('/').pop() ?? p;
const parentOf = (p: string) => (p.includes('/') ? p.slice(0, p.lastIndexOf('/')) : '');

// rows of 30 px plus 1 px gap inside the panel's 10 px padding (clientHeight); a few px of overflow is fine
export function rowsFor(clientHeight: number): number {
  return Math.max(6, Math.floor((clientHeight - 13) / 31));
}

export function defaultOpen(nodes: FileNode[]): Set<string> {
  // folders with few files open by default, plus the objects and scripts folders
  const open = new Set<string>();
  for (const n of nodes) {
    if (n.kind !== 'dir') continue;
    const name = basename(n.path);
    if (name === 'objects' || name === 'scripts' || (n.count ?? 0) <= 2) open.add(n.path);
  }
  return open;
}

export function foldTree(nodes: FileNode[], open: Set<string>, expanded: Set<string>, selected: string | null, maxRows: number): Row[] {
  const children = new Map<string, FileNode[]>();
  for (const n of nodes) {
    const p = parentOf(n.path);
    const list = children.get(p) ?? [];
    list.push(n);
    children.set(p, list);
  }
  const top = children.get('') ?? [];
  const openDirs = top.filter((n) => n.kind === 'dir' && open.has(n.path));
  const fileCount = (dir: string) => (children.get(dir) ?? []).length;

  // how many children each open folder may show
  const quota = new Map<string, number>();
  let left = maxRows - top.length;
  const [primary, ...rest] = openDirs;
  for (const d of rest) {
    const total = fileCount(d.path);
    const show = expanded.has(d.path) || total <= 2 ? total : 2;
    quota.set(d.path, show);
    left -= show + (show < total ? 1 : 0);
  }
  if (primary) {
    const total = fileCount(primary.path);
    const fits = expanded.has(primary.path) || total <= left ? total : Math.max(2, left - 1);
    quota.set(primary.path, fits);
  }

  const rows: Row[] = [];
  const walk = (dir: string, depth: number) => {
    for (const n of children.get(dir) ?? []) {
      if (n.kind === 'file') {
        rows.push({ kind: 'file', path: n.path, name: basename(n.path), depth });
        continue;
      }
      const isOpen = open.has(n.path);
      const kids = (children.get(n.path) ?? []).filter((k) => k.kind === 'file');
      rows.push({ kind: 'dir', path: n.path, name: basename(n.path), depth, count: n.count ?? kids.length, open: isOpen });
      if (!isOpen) continue;
      const limit = depth === 0 ? quota.get(n.path) ?? kids.length : kids.length;
      const shown = kids.slice(0, limit);
      const sel = selected ? kids.find((k) => k.path === selected) : undefined;
      if (sel && !shown.includes(sel) && shown.length) shown[shown.length - 1] = sel;
      for (const k of shown) rows.push({ kind: 'file', path: k.path, name: basename(k.path), depth: depth + 1 });
      if (kids.length > shown.length) rows.push({ kind: 'more', path: n.path, depth: depth + 1, hidden: kids.length - shown.length });
    }
  };
  walk('', 0);
  return rows;
}
