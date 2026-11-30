import assert from 'node:assert/strict';
import { test } from 'node:test';
import { asList, toApiError } from '../src/api/transport.ts';

test('list bodies may be bare arrays or {items, total}', () => {
  assert.deepEqual(asList([1, 2]), [1, 2]);
  assert.deepEqual(asList({ items: [3], total: 1 }), [3]);
  assert.deepEqual(asList(null), []);
});

test('contract errors keep their code, message and detail', () => {
  const e = toApiError({ status: 409, body: { error: { code: 'conflict', message: '锁定', detail: { locked_sessions: 2 } } } });
  assert.equal(e.code, 'conflict');
  assert.equal(e.status, 409);
  assert.deepEqual(e.detail, { locked_sessions: 2 });
  assert.equal(toApiError({ status: 404, body: null }).code, 'not_found');
});
