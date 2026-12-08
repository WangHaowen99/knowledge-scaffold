// Synthetic labels only.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { docTabs } from '../src/docTabs.ts';

const labels = (tabs: { label: string }[]) => tabs.map((t) => t.label);

test('the card lists the original, chunks, summary, text and parse info', () => {
  assert.deepEqual(labels(docTabs({ card: true, showsFile: true, chunkCount: 12, views: [] })), ['原文', '分块 12', '摘要', '正文', '解析信息']);
  assert.deepEqual(labels(docTabs({ card: true, showsFile: false, chunkCount: null, views: [] })), ['分块', '摘要', '正文', '解析信息']);
});

test("a backend's level names replace the summary, text and original tabs, its views sit between summary and text", () => {
  const tabs = docTabs({
    card: true,
    showsFile: true,
    chunkCount: 3,
    labels: { summary: '摘要 L0', content: '结构 L1', file: '预览' },
    views: [{ id: 'overview', label: '概览' }],
  });
  assert.deepEqual(labels(tabs), ['预览', '分块 3', '摘要 L0', '概览', '结构 L1', '解析信息']);
  // the tabs keep their keys, so search hits still open the text tab
  assert.deepEqual(tabs.map((t) => t.key), ['file', 'chunks', 'summary', 'view:overview', 'content', 'info']);
});

test('DA shows its levels in order: a view after the text follows it, views with a slot have no tab', () => {
  const views = [
    { id: 'doctags', label: 'DT', slot: 'content' },
    { id: 'raw', label: '原始 L2', after: 'content' },
    { id: 'media_info', label: '图片识别', slot: 'file' },
  ];
  const tabs = docTabs({ card: true, showsFile: true, labels: { summary: '摘要 L0', content: '结构 L1', file: '预览' }, views });
  assert.deepEqual(labels(tabs), ['预览', '分块', '摘要 L0', '结构 L1', '原始 L2', '解析信息']);
  // a view names itself for this document once read (DA's L2 fell back to the full text)
  const renamed = docTabs({ card: true, showsFile: false, views, viewLabels: { raw: '原始 L2 (Fulltext)' } });
  assert.deepEqual(labels(renamed), ['分块', '摘要', '正文', '原始 L2 (Fulltext)', '解析信息']);
});

test('the side drawer keeps its order with the views after the summary', () => {
  const tabs = docTabs({ card: false, showsFile: true, views: [{ id: 'l1', label: 'L1' }, { id: 'raw', label: 'L2', after: 'content' }] });
  assert.deepEqual(labels(tabs), ['摘要', 'L1', '正文', 'L2', '原文', '分块', '解析信息']);
});

test('a backend that hides the chunk and parse-info tabs (DA) shows neither, in the card or the drawer', () => {
  const hidden = ['chunks', 'info'];
  const labels3 = { summary: '摘要 L0', content: '结构 L1', file: '预览' };
  const views = [{ id: 'raw', label: '原始 L2', after: 'content' }];
  assert.deepEqual(labels(docTabs({ card: true, showsFile: true, chunkCount: 5, labels: labels3, views, hidden })), [
    '预览', '摘要 L0', '结构 L1', '原始 L2',
  ]);
  assert.deepEqual(labels(docTabs({ card: false, showsFile: false, labels: labels3, views, hidden })), ['摘要 L0', '结构 L1', '原始 L2']);
});
