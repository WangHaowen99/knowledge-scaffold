import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { Lineage } from '../src/api/types.ts';
import { bundleWidth, curvePath, docsOf, layoutLineage } from '../src/logic/lineageLayout.ts';

const row = (id: string) => ({ id, title: id.split(':')[1] });
const data: Lineage = {
  sources: [
    { id: 'kb', kind: 'kb', name: '知识库', documents: 4, items: [{ id: 'd1', title: '规程.pdf' }, { id: 'd2', title: '规定.docx' }, { id: 'd3', title: '手册.pdf' }, { id: 'd4', title: '总则.pdf' }] },
    { id: 'up', kind: 'upload', name: '上传资料', documents: 1, items: [{ id: 'u1', title: '铭牌.xlsx' }] },
    { id: 'db', kind: 'connector', name: '运行库', tables: 1, items: [{ id: 't1', title: 'pump_spec' }] },
  ],
  entries: [
    { type: 'object', count: 2, entries: [row('object:泵'), row('object:网')] },
    { type: 'rule', count: 5, entries: ['甲', '乙', '丙', '丁', '戊'].map((t) => row(`rule:${t}`)) },
  ],
  no_provenance: { count: 1, entries: [row('object:班组')] },
  links: [
    { source_doc: 'd1', entry_id: 'object:泵' }, { source_doc: 'd3', entry_id: 'object:泵' }, { source_doc: 'd1', entry_id: 'object:网' },
    { source_doc: 'd4', entry_id: 'object:网' }, { source_doc: 'd1', entry_id: 'rule:丁' }, { source_doc: 'd2', entry_id: 'rule:丁' },
    { source_doc: 'u1', entry_id: 'object:泵' }, { source_doc: 't1', entry_id: 'object:泵' },
  ],
};
const sources = [
  { anchor: 'a', doc: { kind: 'kb' as const, doc_id: 'd1', title: '规程.pdf' } },
  { anchor: 'b', doc: { kind: 'kb' as const, doc_id: 'd2', title: '规定.docx' } },
  { anchor: 'c', doc: { kind: 'kb' as const, doc_id: 'd1', title: '规程.pdf' } },
];

test('bundle width grows with the number of links, between 2 and 9', () => {
  assert.equal(bundleWidth(36, 36), 9);
  assert.equal(bundleWidth(18, 36), 6);
  assert.equal(bundleWidth(1, 100), 2);
  assert.equal(bundleWidth(0, 10), 0);
});

test('the selected entry: its distinct sources listed, its block open with it visible, blue lines to it', () => {
  const l = layoutLineage({ data, docs: docsOf(sources), targets: ['rule:丁'], expanded: ['rule'], onlyMissing: false });
  const docs = l.left.filter((x) => x.kind === 'doc');
  assert.deepEqual(docs.map((d) => d.kind === 'doc' && d.center), [74, 110]);
  const rest = l.left.find((x) => x.kind === 'rest');
  assert.deepEqual(rest && rest.kind === 'rest' && [rest.count, rest.top], [2, 147]);
  const upload = l.left.find((x) => x.kind === 'group' && x.id === 'up');
  assert.equal(upload && upload.kind === 'group' && upload.top, 255);
  const rule = l.blocks.find((b) => b.type === 'rule');
  assert.deepEqual(rule?.rows.map((r) => r.id), ['rule:甲', 'rule:乙', 'rule:丁']);
  assert.equal(rule?.more, 2);
  const blue = l.curves.filter((c) => c.selected);
  assert.equal(blue.length, 2);
  const ruleRow = (rule?.top ?? 0) + 40 + 2 * 30 + 15;
  assert.ok(blue.every((c) => c.y2 === ruleRow));
});

test('bundles: one per source group and type, data mappings dashed, none in the 无出处 view', () => {
  const l = layoutLineage({ data, docs: [], targets: [], expanded: [], onlyMissing: false });
  const grey = l.curves.filter((c) => !c.selected);
  assert.equal(grey.length, 4); // kb→object, kb→rule, upload→object, db→object
  assert.equal(grey.filter((c) => c.dashed).length, 1);
  const toObject = grey.filter((c) => c.y2 >= 50 && c.y2 <= 62).map((c) => c.y2);
  assert.deepEqual(toObject, [50, 56, 62]);
  assert.equal(layoutLineage({ data, docs: [], targets: [], expanded: [], onlyMissing: true }).curves.length, 0);
  assert.match(curvePath(grey[0]), /^M262 \d+ C322 /);
});

test('the no-provenance block is always open and lists the selection', () => {
  const l = layoutLineage({ data, docs: [], targets: ['object:班组'], expanded: [], onlyMissing: true });
  const none = l.blocks.find((b) => b.type === 'none');
  assert.equal(none?.expanded, true);
  assert.deepEqual(none?.rows.map((r) => r.id), ['object:班组']);
  assert.ok((none?.top ?? 0) + (none?.height ?? 0) <= 620);
});
