// Synthetic action calls through the production inbox event handler.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { runInNewContext } from 'node:vm';
import test from 'node:test';
import { pagePath } from '../src/app/router.js';
import * as M from '../src/pages/inbox/inboxModel.js';

const source = await readFile(new URL('../src/pages/inbox/InboxPage.jsx', import.meta.url), 'utf8');
const start = source.indexOf('  const act = async ');
const end = source.indexOf('\n  const batch = async ', start);
assert.ok(start >= 0 && end > start);

function handler(detail, response = { resolved: false, result: {} }) {
  const calls = { paths: [], actions: [], toasts: [], next: 0, reload: 0, busy: [] };
  const act = runInNewContext(`${source.slice(start, end)}\nact;`, {
    view: { item: { kind: 'stale', title: 'Synthetic item' }, detail },
    busy: false, sub: null, pid: 'project_alpha', cur: 'stale:core.publish', M, pagePath,
    navigate: (path) => calls.paths.push(path),
    setBusy: (value) => calls.busy.push(value),
    api: { inboxAction: async (_pid, _id, body) => { calls.actions.push(body.action); return response; } },
    toast: (message) => calls.toasts.push(message),
    DONE_TOAST: { refresh: ['已开始刷新', 'refresh'], keep_stale: ['保持过期', 'check'] },
    errorText: (error) => error.message,
    setRev() {},
    goNext: () => { calls.next += 1; },
    load: async () => { calls.reload += 1; },
  });
  return { act, calls };
}

test('opening a stale page navigates without sending refresh or marking completion', async () => {
  const { act, calls } = handler({ refresh_action: { page: 'publish', label: '前往发布' } });
  assert.equal(await act('refresh'), true);
  assert.deepEqual(calls.paths, ['/p/project_alpha/publish']);
  assert.deepEqual(calls.actions, []);
  assert.deepEqual(calls.toasts, []);
  assert.equal(calls.next, 0);
});

test('the server navigation result also opens the page without claiming a refresh', async () => {
  const { act, calls } = handler({}, { resolved: false, result: { page: 'publish' } });
  assert.equal(await act('refresh'), true);
  assert.deepEqual(calls.paths, ['/p/project_alpha/publish']);
  assert.deepEqual(calls.actions, ['refresh']);
  assert.deepEqual(calls.toasts, []);
  assert.deepEqual(calls.busy, [true, false]);
  assert.equal(calls.next, 0);
});

test('ordinary stale commands still refresh through the action API', async () => {
  const { act, calls } = handler({});
  assert.equal(await act('refresh'), true);
  assert.deepEqual(calls.paths, []);
  assert.deepEqual(calls.actions, ['refresh']);
  assert.deepEqual(calls.toasts, ['已开始刷新']);
});

test('keeping a page stale still sends keep_stale instead of navigating', async () => {
  const { act, calls } = handler({ refresh_action: { page: 'publish', label: '前往发布' } });
  assert.equal(await act('keep_stale'), true);
  assert.deepEqual(calls.paths, []);
  assert.deepEqual(calls.actions, ['keep_stale']);
  assert.deepEqual(calls.toasts, ['保持过期']);
});
