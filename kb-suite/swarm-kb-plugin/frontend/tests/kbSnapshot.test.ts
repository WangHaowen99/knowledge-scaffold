import assert from 'node:assert/strict';
import { test } from 'node:test';
import { kbSnapshotCache, readKbSnapshot, snapshotPollDelay, snapshotRequests } from '../src/kbSnapshot.ts';
import { buildTree } from '../src/folders.ts';
import { statusSegments } from '../src/overview.ts';
import type { KnowledgeBase } from '../src/types.ts';

// Synthetic snapshots: two root folders, nested children and one root-level file.
const kb = {
  id: 'synthetic-kb',
  stats: { documents: 7, completed: 3, processing: 4, failed: 0, chunks: 18 },
} as KnowledgeBase;

test('overview and every folder publish together from one document snapshot', async () => {
  let finish: (value: { items: unknown[] }) => void = () => {};
  let published = false;
  const result = readKbSnapshot(() => Promise.resolve(kb), () => new Promise((resolve) => {
    finish = resolve as typeof finish;
  })).then((snapshot) => { published = true; return snapshot; });
  await Promise.resolve();
  assert.equal(published, false, 'do not publish the overview while its folders are still loading');
  finish({
    items: [
      { path: 'folder-a', documents: 3, completed: 2, processing: 1, queued: 1, failed: 0 },
      { path: 'folder-a/child', documents: 2, completed: 1, processing: 1, queued: 1, failed: 0 },
      { path: 'folder-b', documents: 3, completed: 2, processing: 1, queued: 0, failed: 0 },
    ],
    stats: { documents: 7, completed: 5, processing: 2, queued: 1, failed: 0 },
  } as { items: unknown[] });
  const snapshot = await result;
  const roots = buildTree(snapshot.folders);
  assert.deepEqual(statusSegments(snapshot.kb.stats).map((segment) => segment.value), [5, 1, 1, 0]);
  assert.equal(snapshot.kb.stats.chunks, 18, 'keep counts that the folder snapshot does not provide');
  assert.equal(roots.reduce((n, folder) => n + (folder.completed ?? 0), 0) + 1, snapshot.kb.stats.completed);
  assert.equal(roots.reduce((n, folder) => n + folder.documents, 0) + 1, snapshot.kb.stats.documents);
  assert.equal(roots[0].children[0].completed, 1);
});

test('a failed folder request preserves the previous complete snapshot', async () => {
  let shown = await readKbSnapshot(() => Promise.resolve(kb));
  await assert.rejects(async () => {
    shown = await readKbSnapshot(() => Promise.resolve({ ...kb, stats: { ...kb.stats, completed: 7 } }),
      () => Promise.reject(new Error('synthetic unavailable source')));
  });
  assert.equal(shown.kb.stats.completed, 3);
});

test('late responses cannot overwrite a newer refresh or a different knowledge base', async () => {
  const requests = snapshotRequests();
  const old = requests.begin();
  const fresh = requests.begin();
  assert.equal(requests.current(fresh), true);
  assert.equal(requests.current(old), false);
  requests.invalidate();
  assert.equal(requests.current(fresh), false);
  assert.equal(requests.current(requests.begin()), true);
});

test('quiet knowledge bases refresh less often while parsing and enrichment stay responsive', () => {
  assert.equal(snapshotPollDelay(undefined), 15000);
  assert.equal(snapshotPollDelay({ processing: 0, failed: 3 }), 15000);
  assert.equal(snapshotPollDelay({ processing: 1 }), 3000);
  assert.equal(snapshotPollDelay({ queued: 1 }), 3000);
  assert.equal(snapshotPollDelay({ enriching: 1 }), 3000);
});

test('switching back restores a complete snapshot without mixing user workspaces', () => {
  const workspace = kbSnapshotCache(2);
  const otherWorkspace = kbSnapshotCache();
  const first = { kb, folders: [{ path: 'folder-a', documents: 7 }] };
  workspace.set(first);
  workspace.set({ kb: { ...kb, id: 'synthetic-other' }, folders: [] });
  assert.equal(workspace.get(kb.id), first);
  assert.equal(otherWorkspace.get(kb.id), undefined);
  const updated = { ...first, folders: [{ path: 'folder-a', documents: 8 }] };
  workspace.set(updated);
  assert.equal(workspace.get(kb.id), updated);
  workspace.set({ kb: { ...kb, id: 'synthetic-third' }, folders: [] });
  assert.equal(workspace.get('synthetic-other'), undefined, 'evict the least recently used entry');
  assert.equal(workspace.get(kb.id), updated);
});

test('initial folders can render without waiting for optional knowledge base details', async () => {
  let finish: (value: KnowledgeBase) => void = () => {};
  const folders = { items: [{ path: 'folder-a', documents: 7 }], stats: kb.stats };
  let ready: unknown;
  const reading = readKbSnapshot(() => new Promise((resolve) => { finish = resolve; }),
    () => Promise.resolve(folders), (value) => { ready = value; });
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(ready, folders);
  finish(kb);
  assert.deepEqual((await reading).folders, folders.items);
});
