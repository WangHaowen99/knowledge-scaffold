import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cnCount, entryKey, entryType, fileKind, formatSize, nextRevision, packageMeta, provenancePrompt, shortVersion, totalEntries } from '../src/logic/format.ts';

test('a mapping revision bumps the patch number only', () => {
  assert.equal(nextRevision('1.3.0'), '1.3.1');
  assert.equal(nextRevision('2.0.9'), '2.0.10');
  assert.equal(nextRevision('weird'), 'weird');
});

test('small counts read as Chinese numerals, larger ones as digits', () => {
  assert.equal(cnCount(2), '两');
  assert.equal(cnCount(3), '三');
  assert.equal(cnCount(12), '12');
});

test('file badges follow the extension', () => {
  assert.equal(fileKind('补水泵铭牌参数.xlsx'), 'xls');
  assert.equal(fileKind('失水补水管理规定.docx'), 'doc');
  assert.equal(fileKind('schema.cypher'), 'json');
  assert.equal(fileKind('noext', 'pdf'), 'pdf');
});

test('entry ids split into type and key', () => {
  assert.equal(entryType('rule:失水率超限上报'), 'rule');
  assert.equal(entryKey('rule:失水率超限上报'), '失水率超限上报');
  assert.equal(entryType('补水泵'), 'object');
});

test('sizes, short versions, counts and package meta', () => {
  assert.equal(formatSize(2150), '2.1 KB');
  assert.equal(formatSize(620), '0.6 KB');
  assert.equal(shortVersion('0.3.0'), '0.3');
  assert.equal(totalEntries({ objects: 18, operations: 11, rules: 13, metrics: 6, scripts: 7 }), 55);
  const base = { id: 'pkg_a', name: '甲', status: 'published' as const, current_version: '1.0.0', latest_version: '1.0.0', counts: { objects: 3, operations: 1 } };
  const ext = { ...base, id: 'pkg_b', name: '乙', extends: { package_id: 'pkg_a' } };
  assert.equal(packageMeta(base, [base, ext]), '3 对象 · 1 操作');
  assert.equal(packageMeta(ext, [base, ext]), '扩展自 甲');
});

test('the modeling request for a missing source names the entry and its file', () => {
  assert.equal(
    provenancePrompt({ type: 'object', title: '运行班组', path: 'objects/运行班组.md' }),
    '给对象「运行班组」（objects/运行班组.md）补出处：在资料里找到能支撑它的原文，写进这一条的出处。只补出处，不改别的内容；资料里找不到就告诉我。',
  );
  assert.match(provenancePrompt({ type: 'rule', title: '失水率超限上报' }), /^给规则「失水率超限上报」（rules\/失水率超限上报\.md）补出处/);
});
