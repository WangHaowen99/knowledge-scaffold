// Synthetic Wiki pages and statuses only.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  appendPages,
  contentStartsWith,
  fileExt,
  findNode,
  firstPage,
  folderLabel,
  hasMore,
  mostLinked,
  pageMeta,
  pickSearchHit,
  progressLabel,
  resizedView,
  toggleHidden,
  totalPages,
  wikiPhase,
} from '../src/wikiView.ts';
import type { WikiPageItem, WikiPageType } from '../src/types.ts';

const item = (slug: string) => ({ slug, title: slug }) as WikiPageItem;

test('全部 sums every counted type', () => {
  assert.equal(totalPages({ summary: 4, entity: 9, concept: 6, index: 1 }), 20);
  assert.equal(totalPages({}), 0);
  assert.equal(totalPages(undefined), 0);
});

test('progress counts generating documents, else queued jobs', () => {
  assert.equal(progressLabel({ documents: { processing: 2, pending: 1, completed: 9 }, pending_jobs: 5 }), '生成中 3 篇');
  assert.equal(progressLabel({ documents: {}, pending_jobs: 4 }), '4 个任务');
  assert.equal(progressLabel({ documents: { completed: 3, failed: 1 }, pending_jobs: 0 }), null);
  assert.equal(progressLabel(null), null);
});

test('graph pills: 全部 shows every type, a type toggles', () => {
  const hidden = toggleHidden(new Set(), 'entity');
  assert.deepEqual([...hidden], ['entity']);
  assert.deepEqual([...toggleHidden(hidden, 'concept')].sort(), ['concept', 'entity']);
  assert.deepEqual([...toggleHidden(hidden, 'entity')], []);
  assert.deepEqual([...toggleHidden(new Set(['entity', 'summary'] as const), 'all')], []);
  assert.deepEqual([...hidden], ['entity'], 'the input set is left alone');
});

test('loaded pages grow without duplicates, and 加载更多 follows total', () => {
  const merged = appendPages([item('a'), item('b')], [item('b'), item('c')]);
  assert.deepEqual(merged.map((p) => p.slug), ['a', 'b', 'c']);
  assert.equal(hasMore(200, 450, 200, 200), true);
  assert.equal(hasMore(450, 450, 50, 200), false);
  assert.equal(hasMore(200, undefined, 200, 200), true);
  assert.equal(hasMore(120, undefined, 120, 200), false);
});

test('the summary is not repeated when the content opens with it', () => {
  assert.equal(contentStartsWith('样例泵负责补水。更多见 [[样例阀|阀门]]。', '样例泵负责补水。'), true);
  assert.equal(contentStartsWith('# 样例库\n\n本库收录**示例**数据。', '# 样例库 本库收录示例数据。'), true);
  assert.equal(contentStartsWith('# 样例泵\n\n样例泵负责补水，压力保持稳定。', '样例泵负责补水…'), true);
  assert.equal(contentStartsWith('样例泵的维护周期为一个月。', '样例泵负责补水。'), false);
  assert.equal(contentStartsWith('任意正文', ''), false);
});

test('source type tags come from the file name', () => {
  assert.equal(fileExt('样例手册.PDF'), 'pdf');
  assert.equal(fileExt('report.final.docx'), 'docx');
  assert.equal(fileExt('无扩展名'), null);
  assert.equal(fileExt('.hidden'), null);
  assert.equal(fileExt('name.'), null);
  assert.equal(fileExt(null), null);
});

test('the card meta line leaves out what is missing', () => {
  const time = (v: string) => `T(${v})`;
  assert.deepEqual(pageMeta({ version: 3, last_edit_source: 'llm', updated_at: '2020-01-02' }, time), ['v3', '自动生成', '更新于 T(2020-01-02)']);
  assert.deepEqual(pageMeta({ version: 0, last_edit_source: 'user', updated_at: null }, time), ['人工编辑']);
  assert.deepEqual(pageMeta({ version: 2, last_edit_source: '', updated_at: 'bad' }, () => '—'), ['v2']);
});

test('nothing but a spinner until the status is known; Wiki off with no pages is the empty state', () => {
  assert.equal(wikiPhase(null, null, false), 'loading');
  assert.equal(wikiPhase(null, [], false), 'loading');
  assert.equal(wikiPhase(null, null, true), 'ready', 'a failed status still shows the pages');
  assert.equal(wikiPhase({ enabled: true }, null, false), 'ready');
  assert.equal(wikiPhase({ enabled: false }, null, false), 'loading', 'waits for the list before choosing');
  assert.equal(wikiPhase({ enabled: false }, [], false), 'off');
  assert.equal(wikiPhase({ enabled: false }, [item('a')], false), 'ready', 'pages made before Wiki was turned off');
});

test('the kept first page counts what it cut off as more', () => {
  const many = Array.from({ length: 450 }, (_, i) => item(`p${i}`));
  const kept = firstPage(many, false);
  assert.equal(kept.items.length, 200);
  assert.equal(kept.more, true);
  assert.deepEqual(firstPage([item('a')], false), { items: [item('a')], more: false });
  assert.equal(firstPage([item('a')], true).more, true);
});

test('source folders read a / b, nothing at the top level', () => {
  assert.equal(folderLabel('样例/子目录'), '样例 / 子目录');
  assert.equal(folderLabel('/a//b/'), 'a / b');
  assert.equal(folderLabel('a\\b'), 'a / b');
  assert.equal(folderLabel(''), '');
  assert.equal(folderLabel(undefined), '');
  assert.equal(folderLabel(null), '');
});

test('graph search prefers an exact title, then a prefix, skipping hidden types', () => {
  const node = (title: string, type: WikiPageType = 'entity') => ({ slug: title, title, type });
  const nodes = [node('储能样例系统'), node('样例泵', 'concept'), node('样例'), node('Sample Valve')];
  assert.equal(findNode(nodes, '样例', new Set())?.slug, '样例');
  assert.equal(findNode(nodes, '样例泵', new Set(['concept'])), null);
  assert.equal(findNode(nodes.slice(0, 2), '样例', new Set())?.slug, '样例泵');
  assert.equal(findNode(nodes, 'valve', new Set())?.slug, 'Sample Valve');
  assert.equal(findNode(nodes, '  ', new Set()), null);
  assert.equal(findNode(nodes, '不存在', new Set()), null);
});

test('a remote search hit prefers the closest title, index pages last', () => {
  const page = (title: string, page_type: WikiPageType = 'entity') => ({ slug: title, title, page_type });
  const hits = [page('A05_样例甲与样例乙要点', 'summary'), page('样例甲'), page('样例甲集团')];
  assert.equal(pickSearchHit(hits, '样例甲')?.slug, '样例甲');
  assert.equal(pickSearchHit(hits, '样例甲集')?.slug, '样例甲集团');
  assert.equal(pickSearchHit([page('别名命中'), page('另一页')], '只在摘要里')?.slug, '别名命中', 'backend order when no title matches');
  assert.equal(pickSearchHit([page('样例甲', 'index'), page('关于样例甲')], '样例甲')?.slug, '关于样例甲');
  assert.equal(pickSearchHit([page('样例甲', 'index')], '样例甲')?.slug, '样例甲');
  assert.equal(pickSearchHit([], '样例甲'), null);
});

test('the graph opens on its most-linked shown node, ties settled the same way every time', () => {
  const node = (slug: string, type: WikiPageType = 'entity', degree = 0) => ({ slug, title: slug, type, degree });
  const a = node('样例甲', 'entity', 1);
  const b = node('样例乙', 'concept', 9);
  const c = node('样例丙', 'summary', 2);
  const d = node('样例丁');
  const edges = [
    { source: a, target: b },
    { source: a, target: c },
    { source: a, target: d },
    { source: b, target: c },
    { source: d, target: d },
  ];
  assert.equal(mostLinked([d, c, b, a], edges, new Set())?.slug, '样例甲', 'loaded links, not the overall degree');
  assert.equal(mostLinked([a, b, c, d], edges, new Set(['entity'])), b, 'hidden nodes and their links do not count');
  assert.equal(mostLinked([a, b], [], new Set())?.slug, '样例乙', 'a tie goes to the higher degree');
  const e = node('b');
  const f = node('a');
  assert.equal(mostLinked([e, f], [{ source: e, target: f }], new Set())?.slug, 'a', 'then to the smaller slug');
  assert.equal(mostLinked([f, e], [{ source: e, target: f }], new Set())?.slug, 'a', 'whatever the order');
  assert.equal(mostLinked([a], edges, new Set(['entity'])), null);
  assert.equal(mostLinked([], [], new Set()), null);
});

test('a resized graph keeps its middle, then nudges the selection back on screen', () => {
  const wide = { width: 1000, height: 600 };
  const narrow = { width: 600, height: 600 };
  const view = { x: 500, y: 300, k: 2 };
  assert.deepEqual(resizedView(view, wide, narrow), { x: 300, y: 300, k: 2 }, 'the column opens');
  assert.deepEqual(resizedView({ x: 300, y: 300, k: 2 }, narrow, wide), view, 'the column closes');
  const keep = (x: number, y: number) => ({ x, y, marginX: 50, marginY: 30 });
  assert.deepEqual(resizedView(view, wide, narrow, keep(0, 0)), { x: 300, y: 300, k: 2 }, 'already in view');
  assert.deepEqual(resizedView(view, wide, narrow, keep(-150, 0)), { x: 350, y: 300, k: 2 }, 'off the left edge');
  assert.deepEqual(resizedView(view, wide, narrow, keep(200, 0)), { x: 150, y: 300, k: 2 }, 'off the right edge');
  assert.deepEqual(resizedView(view, wide, { width: 600, height: 300 }, keep(0, 120)), { x: 300, y: 30, k: 2 }, 'off the bottom');
  assert.deepEqual(resizedView(view, wide, { width: 80, height: 600 }, keep(10, 0)), { x: 20, y: 300, k: 2 }, 'too narrow: centred');
});
