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

test('a plugin answer is the payload itself; a refusal keeps its status', async () => {
  const { settle } = await import('../src/api/plugin.ts');
  const answer = { status: 200, body: { items: [], total: 0 }, headers: {} };
  assert.deepEqual(settle({ type: 'res', id: 'a', ok: true, payload: answer }), { ok: true, value: answer });
  const refused = settle({ type: 'res', id: 'b', ok: false, payload: { status: 403 }, error: '没有权限', code: 'forbidden' });
  assert.equal(refused.ok, false);
  if (!refused.ok) assert.deepEqual([refused.error.code, refused.error.message, refused.error.status], ['forbidden', '没有权限', 403]);
  const broken = settle({ type: 'res', id: 'c', ok: false });
  if (!broken.ok) assert.equal(broken.error.status, 502);
});
