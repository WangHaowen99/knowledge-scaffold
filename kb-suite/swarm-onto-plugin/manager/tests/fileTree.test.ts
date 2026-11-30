import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { FileNode } from '../src/api/types.ts';
import { defaultOpen, foldTree, rowsFor } from '../src/logic/fileTree.ts';

const files = (dir: string, n: number, ext = 'md'): FileNode[] => [
  { path: dir, kind: 'dir', count: n },
  ...Array.from({ length: n }, (_, i) => ({ path: `${dir}/f${String(i).padStart(2, '0')}.${ext}`, kind: 'file' as const })),
];
const nodes: FileNode[] = [
  { path: 'manifest.yaml', kind: 'file' }, { path: 'index.md', kind: 'file' },
  ...files('objects', 18), ...files('operations', 11), ...files('rules', 13), ...files('metrics', 6), ...files('scripts', 7, 'py'), ...files('mappings', 1, 'json'),
];

test('a 668 px panel shows 21 rows: eight objects, two scripts, the mapping file', () => {
  assert.equal(rowsFor(666), 21);
  const rows = foldTree(nodes, defaultOpen(nodes), new Set(), null, rowsFor(666));
  assert.equal(rows.length, 21);
  const objects = rows.filter((r) => r.kind === 'file' && r.path.startsWith('objects/'));
  assert.equal(objects.length, 8);
  assert.deepEqual(rows.filter((r) => r.kind === 'more').map((r) => r.kind === 'more' && [r.path, r.hidden]), [['objects', 10], ['scripts', 5]]);
  assert.ok(rows.some((r) => r.kind === 'file' && r.path === 'mappings/f00.json'));
});

test('the selected file is always visible, and "另 N 个" expands a folder', () => {
  const sel = 'objects/f15.md';
  const rows = foldTree(nodes, defaultOpen(nodes), new Set(), sel, 21);
  assert.ok(rows.some((r) => r.kind === 'file' && r.path === sel));
  const all = foldTree(nodes, defaultOpen(nodes), new Set(['objects']), null, 21);
  assert.equal(all.filter((r) => r.kind === 'file' && r.path.startsWith('objects/')).length, 18);
});
