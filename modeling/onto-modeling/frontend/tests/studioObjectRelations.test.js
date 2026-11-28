import assert from 'node:assert/strict';
import test from 'node:test';
import { formFromEntry, summarizeFormChanges } from '../src/pages/studio/studioModel.js';

// Fully synthetic objects; both documents declare the same directed relation.
const target = { id: 'object:object_b', key: 'object_b', kind: 'object', name: 'object_b' };
const outgoing = { target, label: 'links_to' };
const backlink = { source: target, relation: 'references' };

test('a local attribute rule change remains visible in the form diff', () => {
  const entry = { kind: 'object', key: 'object_a', name: 'object_a', fields: [
    { name: 'local_note', column: 'local_note', type: 'string', rules: '无' },
  ] };
  const form = formFromEntry(entry);
  assert.equal(form.fields[0].rules, '无');
  assert.deepEqual(summarizeFormChanges(entry, form), []);
  form.fields[0].rules = '非库字段：合成备注';
  assert.deepEqual(summarizeFormChanges(entry, form), ['修改属性「local_note」']);
});

test('outgoing object relations survive reciprocal references', () => {
  const entry = { kind: 'object', id: 'object:object_a', key: 'object_a', name: 'object_a',
    relations: { declared: [outgoing, outgoing], mentions: [] }, backlinks: [backlink] };
  const before = structuredClone(entry);
  const form = formFromEntry(entry);
  assert.deepEqual(form.relations, [target.id]);
  assert.deepEqual(summarizeFormChanges(entry, form), []);
  assert.deepEqual(entry, before);
});

test('a backlink alone does not become an outgoing object relation', () => {
  const entry = { kind: 'object', relations: { declared: [], mentions: [outgoing] }, backlinks: [backlink] };
  assert.deepEqual(formFromEntry(entry).relations, []);
});

test('operation declared object relations survive reciprocal references', () => {
  const entry = { kind: 'operation', relations: { declared: [outgoing] }, backlinks: [backlink] };
  assert.deepEqual(formFromEntry(entry).relations, [target.id]);
});

test('operation backlinks and mentions do not create object associations', () => {
  const entry = { kind: 'operation', relations: { declared: [], mentions: [outgoing] }, backlinks: [backlink] };
  assert.deepEqual(formFromEntry(entry).relations, []);
});

for (const kind of ['operation', 'rule']) {
  test(`operation keeps the existing backlink filter for ${kind} targets`, () => {
    const ref = { id: `${kind}:entry_b` };
    const entry = { kind: 'operation', relations: { declared: [{ target: ref }] }, backlinks: [{ source: ref }] };
    assert.deepEqual(formFromEntry(entry).relations, []);
  });
}
