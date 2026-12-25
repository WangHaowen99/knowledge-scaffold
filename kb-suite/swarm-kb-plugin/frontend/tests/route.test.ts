// Synthetic ids only.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { parseKbRoute, pickDocument, resolveKbRoute, type DocName } from '../src/route.ts';

test('a document route carries the page and the passage', () => {
  assert.deepEqual(parseKbRoute('#/kbs/kb%201/docs/d%2F1?page=12&text=%E5%A4%B1%E6%B0%B4%E7%8E%87'), {
    kb: 'kb 1',
    doc: 'd/1',
    focus: { page: 12, text: '失水率' },
  });
});

test('a knowledge base alone, or a document without a place', () => {
  assert.deepEqual(parseKbRoute('#/kbs/kb1'), { kb: 'kb1' });
  assert.deepEqual(parseKbRoute('#/kbs/kb1/'), { kb: 'kb1' });
  assert.deepEqual(parseKbRoute('#/kbs/kb1/docs/d1'), { kb: 'kb1', doc: 'd1' });
  assert.deepEqual(parseKbRoute('#/kbs/kb1/docs/d1?page=0&text=%20'), { kb: 'kb1', doc: 'd1' });
  assert.deepEqual(parseKbRoute('#/kbs/kb1/docs/d1?page=2.5&anchor=file%3Ax'), { kb: 'kb1', doc: 'd1' });
});

test('hashes it does not know are ignored', () => {
  assert.equal(parseKbRoute(''), null);
  assert.equal(parseKbRoute('#/packages/p1'), null);
  assert.equal(parseKbRoute('#/kbs/'), null);
  assert.equal(parseKbRoute('#/kbs?title=a.pdf'), null);
  assert.equal(parseKbRoute('#/kbs/%E0%A4%A/docs/d1'), null);
});

// The address the 本体包 page sends for a provenance item that has no ids, only names (a seeded package's PDF);
// the task page builds it with kbHash, whose test pins the same string.
const BY_NAME =
  '#/kbs?kb_name=%E6%8D%A2%E7%83%AD%E7%AB%99%E8%BF%90%E7%BB%B4%E7%9F%A5%E8%AF%86%E5%BA%93' +
  '&title=%E4%B8%80%E6%AC%A1%E7%BD%91%E8%BF%90%E8%A1%8C%E8%B0%83%E5%BA%A6%E8%A7%84%E7%A8%8B%EF%BC%882025+%E4%BF%AE%E8%AE%A2%EF%BC%89.pdf' +
  '&folder=%E8%BF%90%E8%A1%8C%E8%A7%84%E7%A8%8B%2F%E4%B8%80%E6%AC%A1%E7%BD%91&page=12&text=%E5%A4%B1%E6%B0%B4%E7%8E%87';

test('a route by names: knowledge base by name, document by title and folder', () => {
  assert.deepEqual(parseKbRoute(BY_NAME), {
    kbName: '换热站运维知识库',
    title: '一次网运行调度规程（2025 修订）.pdf',
    folder: '运行规程/一次网',
    focus: { page: 12, text: '失水率' },
  });
  assert.deepEqual(parseKbRoute('#/kbs/kb1?title=a.pdf&page=3'), { kb: 'kb1', title: 'a.pdf', focus: { page: 3 } });
  assert.deepEqual(parseKbRoute('#/kbs?kb_name=%E5%BA%93'), { kbName: '库' });
});

const KBS = [
  { id: 'kb_other', name: '设备手册库' },
  { id: 'kb_ops', name: '换热站运维知识库' },
];
const DOCS: Record<string, DocName[]> = {
  kb_ops: [
    { id: 'doc_dispatch', title: '一次网运行调度规程（2025 修订）.pdf', file_name: '一次网运行调度规程（2025 修订）.pdf', folder_path: '运行规程/一次网' },
    { id: 'doc_makeup', title: '失水补水管理规定.docx', file_name: null, folder_path: '运行规程/一次网' },
  ],
  kb_other: [],
};

function lister(docs = DOCS) {
  const calls: [string, string | undefined][] = [];
  const list = async (kb: string, q?: string) => {
    calls.push([kb, q]);
    return (docs[kb] ?? []).filter((d) => !q || d.title.includes(q));
  };
  return { calls, list };
}

test('a route by names opens the document it names (the PDF that only switched to the list before)', async () => {
  const { calls, list } = lister();
  const route = parseKbRoute(BY_NAME);
  assert.ok(route);
  assert.deepEqual(await resolveKbRoute(route, KBS, list), {
    kb: 'kb_ops',
    doc: 'doc_dispatch',
    focus: { page: 12, text: '失水率' },
  });
  assert.deepEqual(calls, [['kb_ops', '一次网运行调度规程（2025 修订）']]);
});

test('ids need no lookup; unknown names say what is missing', async () => {
  const { calls, list } = lister();
  assert.deepEqual(await resolveKbRoute({ kb: 'kb_ops', doc: 'd1', focus: { page: 2 } }, KBS, list), { kb: 'kb_ops', doc: 'd1', focus: { page: 2 } });
  assert.deepEqual(await resolveKbRoute({ kb: 'kb_ops' }, KBS, list), { kb: 'kb_ops' });
  assert.deepEqual(calls, []);
  assert.deepEqual(await resolveKbRoute({ kb: 'kb_gone', doc: 'd1' }, KBS, list), {});
  assert.deepEqual(await resolveKbRoute({ kbName: '没有这个库', title: 'a.pdf' }, KBS, list), {});
  assert.deepEqual(await resolveKbRoute({ kbName: '换热站运维知识库', title: '不在库里.pdf' }, KBS, list), { kb: 'kb_ops' });
});

test('a title written a little differently is found in the full list when the search misses it', async () => {
  const { calls, list } = lister();
  const found = await resolveKbRoute({ kb: 'kb_ops', title: '一次网运行调度规程(2025_修订).pdf' }, KBS, list);
  assert.equal(found.doc, 'doc_dispatch');
  assert.deepEqual(calls.at(-1), ['kb_ops', undefined]);
});

test('the same title in two folders: the folder decides', () => {
  const docs: DocName[] = [
    { id: 'a', title: '巡检记录.xlsx', folder_path: '检修记录/2024' },
    { id: 'b', title: '巡检记录.xlsx', folder_path: '/检修记录/2025/' },
  ];
  assert.equal(pickDocument(docs, '巡检记录.xlsx', '检修记录/2025'), 'b');
  assert.equal(pickDocument(docs, '巡检记录.xlsx'), 'a');
  assert.equal(pickDocument(docs, '巡检记录.pdf'), null);
  assert.equal(pickDocument([{ id: 'c', title: '巡检记录' }], '巡检记录.xlsx'), 'c');
  assert.equal(pickDocument(docs, '别的.xlsx'), null);
});

test('knowledge citations carry an opaque evidence id without accepting fallback text', () => {
  const link = '#/kbs/ojw_kb/docs/ojw_doc?evidence=ref-1';
  assert.deepEqual(parseKbRoute(link + '&text=irrelevant&page=5'), { kb: 'ojw_kb', doc: 'ojw_doc', evidence: 'ref-1' });
  for (const invalid of [link + '&evidence=two', link + '%2Fother', link.replace('ojw_doc', 'other'), link.replace('ref-1', '')]) {
    assert.equal(parseKbRoute(invalid), null);
  }
});
