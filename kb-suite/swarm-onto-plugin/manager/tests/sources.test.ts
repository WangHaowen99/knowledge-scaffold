// node --test. Synthetic ids only; the shapes are onto-hub's §6 answers.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { LineageGroup, Provenance } from '../src/api/types.ts';
import { packageKbs, sourceTarget } from '../src/logic/sources.ts';

const PDF: Provenance = {
  anchor: 'file:resource/others/一次网运行调度规程（2025 修订）.pdf#p:12',
  quote: ' 一次网小时失水率超过循环水量的 1% 时…… ',
  doc: {
    kind: 'kb', kb_id: null, doc_id: null, title: '一次网运行调度规程（2025 修订）.pdf', kb_name: '换热站运维知识库',
    folder: '运行规程/一次网', page: 12, locator: null,
  },
  resolvable: true,
};

test('a source with ids opens its document at the place', () => {
  const p: Provenance = { ...PDF, doc: { ...PDF.doc, kb_id: 'kb_ops', doc_id: 'doc_dispatch' } };
  assert.deepEqual(sourceTarget(p), {
    kind: 'kb', kb_id: 'kb_ops', doc_id: 'doc_dispatch', kb_name: '换热站运维知识库', title: '一次网运行调度规程（2025 修订）.pdf',
    folder: '运行规程/一次网', page: 12, quote: '一次网小时失水率超过循环水量的 1% 时……',
  });
});

// The 4th run's PDF: no ids, only names. It used to go out without a knowledge base and the 知识库 page stayed on its list.
test('a source without ids goes by knowledge base name, title and folder', () => {
  assert.deepEqual(sourceTarget(PDF), {
    kind: 'kb', kb_name: '换热站运维知识库', title: '一次网运行调度规程（2025 修订）.pdf', folder: '运行规程/一次网', page: 12,
    quote: '一次网小时失水率超过循环水量的 1% 时……',
  });
});

test('uploads, tables and sources naming no knowledge base lead nowhere', () => {
  assert.equal(sourceTarget({ ...PDF, doc: { kind: 'upload', title: '换热站台账.xlsx', folder: 'others' } }), null);
  assert.equal(sourceTarget({ ...PDF, doc: { kind: 'table', title: 'pump_spec' } }), null);
  assert.equal(sourceTarget({ ...PDF, doc: { ...PDF.doc, kb_name: ' ' } }), null);
  const docx: Provenance = { anchor: 'file:resource/others/失水补水管理规定.docx#L18', doc: { kind: 'kb', kb_id: 'kb_ops', doc_id: 'doc_makeup', title: '失水补水管理规定.docx', page: null, locator: '第 18 行' } };
  assert.deepEqual(sourceTarget(docx), { kind: 'kb', kb_id: 'kb_ops', doc_id: 'doc_makeup', title: '失水补水管理规定.docx' });
});

test('the package\'s knowledge bases: kb groups with an id, each once', () => {
  const groups: LineageGroup[] = [
    { id: 'kb:kb_ops', kind: 'kb', name: '换热站运维知识库', kb_id: 'kb_ops', documents: 21, items: [] },
    // the same knowledge base known by name only (materials never tied to ids): nothing to choose
    { id: 'kb:换热站运维知识库', kind: 'kb', name: '换热站运维知识库', documents: 2, items: [] },
    { id: 'kb:kb_dev', kind: 'kb', name: '设备手册库', kb_id: 'kb_dev', documents: 3, items: [] },
    { id: 'kb:kb_ops#2', kind: 'kb', name: '换热站运维知识库', kb_id: 'kb_ops', documents: 1, items: [] },
    { id: 'upload', kind: 'upload', name: '上传资料', documents: 1, items: [] },
    { id: 'connector:con_1', kind: 'connector', name: '运行数据库', tables: 8, items: [] },
  ];
  assert.deepEqual(packageKbs(groups), [{ kb_id: 'kb_ops', name: '换热站运维知识库' }, { kb_id: 'kb_dev', name: '设备手册库' }]);
  assert.deepEqual(packageKbs(undefined), []);
});
