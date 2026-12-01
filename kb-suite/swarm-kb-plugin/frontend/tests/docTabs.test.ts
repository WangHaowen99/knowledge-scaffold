// Synthetic labels only.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { docTabs } from '../src/docTabs.ts';

const labels = (tabs: { label: string }[]) => tabs.map((t) => t.label);

test('the card lists the original, chunks, summary, text and parse info', () => {
  assert.deepEqual(labels(docTabs({ card: true, showsFile: true, chunkCount: 12, views: [] })), ['原文', '分块 12', '摘要', '正文', '解析信息']);
  assert.deepEqual(labels(docTabs({ card: true, showsFile: false, chunkCount: null, views: [] })), ['分块', '摘要', '正文', '解析信息']);
});

test("a backend's level names replace the summary and text tabs, its views sit between them", () => {
  const tabs = docTabs({
    card: true,
    showsFile: true,
    chunkCount: 3,
    labels: { summary: 'L0 摘要', content: 'L2 全文' },
    views: [{ id: 'l1', label: 'L1 概览与结构' }],
  });
  assert.deepEqual(labels(tabs), ['原文', '分块 3', 'L0 摘要', 'L1 概览与结构', 'L2 全文', '解析信息']);
  // the tabs keep their keys, so search hits still open the text tab
  assert.deepEqual(tabs.map((t) => t.key), ['file', 'chunks', 'summary', 'view:l1', 'content', 'info']);
});

test('the side drawer keeps its order with the views after the summary', () => {
  const tabs = docTabs({ card: false, showsFile: true, views: [{ id: 'l1', label: 'L1' }] });
  assert.deepEqual(labels(tabs), ['摘要', 'L1', '正文', '原文', '分块', '解析信息']);
});
