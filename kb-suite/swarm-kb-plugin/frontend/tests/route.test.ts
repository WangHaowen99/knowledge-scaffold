// Synthetic ids only.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { parseKbRoute } from '../src/route.ts';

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
  assert.equal(parseKbRoute('#/kbs/%E0%A4%A/docs/d1'), null);
});
