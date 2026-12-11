import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ancestors, buildTree, countSubfolders, findFolder, hitFolders, joinFolder, normFolder, relativeFolder } from '../src/folders.ts';
import { completedPercent, folderState, folderStates, pipelineSteps, ringArcs, statusSegments, topTypes, typeGroups } from '../src/overview.ts';

// Synthetic folder lists.
test('an upload selection creates its full folder tree before any file is acknowledged', () => {
  const startedAt = '2025-01-01T10:00:00Z';
  const pending = [
    { folder: 'examples/notes', startedAt },
    { folder: 'examples', startedAt },
    { folder: 'rejected', startedAt, error: 'cancelled' },
  ];
  const tree = buildTree([], pending);
  assert.deepEqual(tree.map((n) => [n.path, n.documents, n.pendingUploads]), [['examples', 0, 2]]);
  assert.equal(findFolder(tree, 'examples/notes')?.pendingUploads, 1);
  const acknowledged = [{ path: 'examples', documents: 1 }, { path: 'examples/notes', documents: 1 }];
  const refreshed = buildTree(acknowledged, [{ ...pending[0], done: true }, ...pending.slice(1)]);
  assert.deepEqual(refreshed.map((n) => [n.path, n.documents, n.pendingUploads]), [['examples', 1, 1]]);
  assert.equal(findFolder(refreshed, 'examples/notes')?.pendingUploads, 0);
});

test('folder upload order survives changing document counts and a differently ordered server response', () => {
  const earlier = { path: 'z-first', documents: 1, first_uploaded_at: '2025-01-01T10:00:00Z' };
  const later = { path: 'a-second', documents: 5, first_uploaded_at: '2025-01-02T10:00:00Z' };
  for (const response of [[later, earlier], [earlier, { ...later, documents: 9 }]]) {
    assert.deepEqual(buildTree(response).map((n) => n.path), ['z-first', 'a-second']);
  }
});

test('folder paths are normalised and joined', () => {
  assert.equal(normFolder('/规程\\一次网/'), '规程/一次网');
  assert.equal(joinFolder('规程', '', undefined, '一次网/'), '规程/一次网');
  assert.deepEqual(ancestors('a/b/c'), ['a', 'a/b', 'a/b/c']);
  assert.equal(relativeFolder('规程/一次网/甲', '规程'), '一次网/甲');
  assert.equal(relativeFolder('规程', '规程'), '');
  assert.equal(relativeFolder('规程/一次网', ''), '规程/一次网');
});

test('the tree nests folders by path and keeps the counts of each level', () => {
  const tree = buildTree([
    { path: '规程', documents: 7, failed: 1 },
    { path: '规程/一次网', documents: 4 },
    { path: '规程/二次网', documents: 3, failed: 1 },
    { path: '手册', documents: 2 },
  ]);
  assert.deepEqual(tree.map((n) => n.name), ['规程', '手册']); // by pinyin
  const top = findFolder(tree, '规程')!;
  assert.deepEqual(top.children.map((n) => n.path), ['规程/二次网', '规程/一次网']); // 二 (er) before 一 (yi)
  assert.equal(findFolder(tree, '规程/二次网')!.failed, 1);
  assert.equal(findFolder(tree, '规程/三次网'), null);
  assert.equal(countSubfolders(top), 2);
});

test('a folder missing from the list is added above its subfolders', () => {
  const tree = buildTree([{ path: 'a/b', documents: 3 }, { path: 'a/c', documents: 2 }]);
  assert.equal(tree.length, 1);
  assert.equal(tree[0].path, 'a');
  assert.equal(tree[0].documents, 5);
});

test('queued documents are a segment of their own, taken out of processing', () => {
  const segments = statusSegments({ completed: 119, processing: 7, queued: 3, failed: 2 });
  assert.deepEqual(segments.map((s) => [s.key, s.value]), [['completed', 119], ['processing', 4], ['pending', 3], ['failed', 2]]);
  // a backend that does not report queued documents keeps them inside processing
  assert.deepEqual(statusSegments({ completed: 1, processing: 2, failed: 0 }).map((s) => s.key), ['completed', 'processing', 'failed']);
  assert.equal(statusSegments({ completed: 1, processing: 0, failed: 0, cancelled: 2 }).at(-1)!.label, '已取消');
});

test('the pipeline always has four steps: off features say so, uncounted numbers are dashes', () => {
  const stats = { documents: 128, completed: 120, processing: 0, failed: 0, chunks: 3412, questions: 9870, wiki_pages: 214 };
  assert.deepEqual(pipelineSteps(stats, { questions: true, wiki: true }).map((s) => s.value), [128, 3412, 9870, 214]);
  // kb-service with both features off: counted 0, shown as 未开启
  const off = pipelineSteps({ documents: 18, completed: 18, processing: 0, failed: 0, chunks: 40, questions: 0, wiki_pages: 0 }, { questions: false, wiki: false });
  assert.deepEqual(off.map((s) => [s.label, s.value, s.off ?? false]), [['文档', 18, false], ['分块', 40, false], ['生成问题', undefined, true], ['Wiki 页', undefined, true]]);
  // a feature switched off after it produced numbers keeps showing them
  assert.equal(pipelineSteps({ ...stats, questions: 12 }, { questions: false })[2].value, 12);
  // a backend that counts neither chunks nor questions; Wiki pages from its Wiki status
  const da = pipelineSteps({ documents: 14, completed: 14, processing: 0, failed: 0 }, { wikiPages: 31 });
  assert.deepEqual(da.map((s) => [s.value, s.off ?? false, Boolean(s.hint)]), [[14, false, false], [undefined, false, true], [undefined, false, true], [31, false, false]]);
  // its Wiki status counted only part of the pages: a lower bound
  assert.equal(pipelineSteps({ documents: 14, completed: 14, processing: 0, failed: 0 }, { wikiPages: 500, wikiPartial: true })[3].more, true);
});

test('the status ring splits the circle by status and reports the completed share', () => {
  const segments = statusSegments({ completed: 73, processing: 0, queued: 0, failed: 6 });
  const arcs = ringArcs(segments);
  assert.deepEqual(arcs.map((a) => a.key), ['completed', 'failed']);
  assert.ok(Math.abs(arcs[1].start + arcs[1].length - 1) < 1e-9);
  assert.equal(completedPercent(segments), 92);
  assert.equal(completedPercent(statusSegments({ completed: 999, processing: 0, failed: 1 })), 99);
  assert.equal(completedPercent(statusSegments({ completed: 0, processing: 0, failed: 0 })), null);
  assert.deepEqual(ringArcs(statusSegments({ completed: 0, processing: 0, failed: 0 })), []);
});

test('a folder card shows failures before work in progress', () => {
  assert.deepEqual(folderState({ path: 'a', documents: 5, completed: 3, processing: 1, failed: 1 }), { tone: 'danger', label: '失败 1' });
  assert.deepEqual(folderState({ path: 'a', documents: 5, completed: 4, processing: 1, failed: 0 }), { tone: 'info', label: '处理中 1' });
  assert.deepEqual(folderState({ path: 'a', documents: 5, completed: 5, processing: 0, failed: 0 }), { tone: 'success', label: '全部完成' });
  assert.equal(folderState({ path: 'a', documents: 5 }), null);
  assert.deepEqual(topTypes({ pdf: 2, docx: 5, xlsx: 2, md: 1 }), [['docx', 5], ['pdf', 2], ['xlsx', 2]]);
  // a card shows work in progress, queued and failed files side by side
  assert.deepEqual(folderStates({ path: 'a', documents: 24, completed: 16, processing: 7, queued: 2, failed: 1 }).map((b) => b.label), ['处理中 5', '排队中 2', '失败 1']);
  assert.deepEqual(folderStates({ path: 'a', documents: 3, completed: 3, processing: 0, failed: 0 }).map((b) => b.label), ['全部完成']);
  // file types folded into kinds
  assert.deepEqual(typeGroups({ pdf: 28, docx: 10, doc: 4, xlsx: 3, csv: 1, ofd: 1 }), [
    { key: 'pdf', label: 'PDF', n: 28 },
    { key: 'doc', label: 'Word', n: 14 },
    { key: 'xls', label: 'Excel', n: 4 },
  ]);
  assert.deepEqual(typeGroups({ ofd: 2 }), [{ key: 'ofd', label: 'OFD', n: 2 }]);
});

test('search hits are counted in their folder and the folders above it', () => {
  const { counts, total } = hitFolders([
    { chunk_type: 'text', folder_path: '规程/一次网' },
    { chunk_type: 'text', folder_path: '规程/一次网' },
    { chunk_type: 'text', folder_path: '手册' },
    { chunk_type: 'text', folder_path: '' },
    { chunk_type: 'wiki_page', folder_path: null },
  ]);
  assert.equal(total, 4);
  assert.deepEqual([...counts.entries()], [['规程', 2], ['规程/一次网', 2], ['手册', 1]]);
});
