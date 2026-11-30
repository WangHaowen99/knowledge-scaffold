// The folder tree of a knowledge base, built from its folder list (contract 9.8).
import type { FolderItem } from './types';

export interface FolderNode extends FolderItem {
  name: string;
  children: FolderNode[];
}

export function normFolder(path?: string | null): string {
  return (path ?? '')
    .replace(/\\/g, '/')
    .split('/')
    .filter(Boolean)
    .join('/');
}

export function joinFolder(...parts: (string | null | undefined)[]): string {
  return normFolder(parts.filter(Boolean).join('/'));
}

export function folderName(path: string): string {
  const parts = normFolder(path).split('/');
  return parts[parts.length - 1];
}

/** ``a/b/c`` -> ``['a', 'a/b', 'a/b/c']`` */
export function ancestors(path: string): string[] {
  const parts = normFolder(path).split('/').filter(Boolean);
  return parts.map((_, i) => parts.slice(0, i + 1).join('/'));
}

/** Where a document sits below ``current``: ``''`` when it is directly in it. */
export function relativeFolder(docFolder: string | null | undefined, current: string): string {
  const doc = normFolder(docFolder);
  const base = normFolder(current);
  if (!base) return doc;
  return doc === base ? '' : doc.startsWith(`${base}/`) ? doc.slice(base.length + 1) : doc;
}

/** Nested nodes, sorted by name; a folder the list skipped but a subfolder needs is added with the subfolder's counts. */
export function buildTree(items: FolderItem[]): FolderNode[] {
  const nodes = new Map<string, FolderNode>();
  for (const item of items) {
    const path = normFolder(item.path);
    if (path) nodes.set(path, { ...item, path, name: folderName(path), children: [] });
  }
  for (const path of [...nodes.keys()]) {
    for (const parent of ancestors(path).slice(0, -1)) {
      if (!nodes.has(parent)) nodes.set(parent, { path: parent, documents: 0, name: folderName(parent), children: [] });
    }
  }
  const roots: FolderNode[] = [];
  for (const node of nodes.values()) {
    const parent = ancestors(node.path).slice(-2, -1)[0];
    (parent ? nodes.get(parent)!.children : roots).push(node);
  }
  const fill = (list: FolderNode[]) => {
    list.sort((a, b) => a.name.localeCompare(b.name, 'zh-CN', { numeric: true }));
    for (const node of list) {
      fill(node.children);
      if (!node.documents && node.children.length) node.documents = node.children.reduce((n, c) => n + c.documents, 0);
    }
  };
  fill(roots);
  return roots;
}

export function findFolder(tree: FolderNode[], path: string): FolderNode | null {
  const target = normFolder(path);
  for (const node of tree) {
    if (node.path === target) return node;
    if (target.startsWith(`${node.path}/`)) return findFolder(node.children, target);
  }
  return null;
}

/** All folders below ``node`` (the node itself not included). */
export function countSubfolders(node: FolderNode): number {
  return node.children.reduce((n, c) => n + 1 + countSubfolders(c), 0);
}

/** Search hits per folder, each counted in its folder and every folder above it; Wiki hits have no folder. */
export function hitFolders(hits: { chunk_type: string; folder_path?: string | null }[]): { counts: Map<string, number>; total: number } {
  const counts = new Map<string, number>();
  let total = 0;
  for (const hit of hits) {
    if (hit.chunk_type === 'wiki_page') continue;
    total++;
    for (const path of ancestors(hit.folder_path ?? '')) counts.set(path, (counts.get(path) ?? 0) + 1);
  }
  return { counts, total };
}
