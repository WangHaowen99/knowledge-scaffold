import assert from 'node:assert/strict';
import { test } from 'node:test';
import { startPolling } from '../src/polling.ts';

test('polls an empty view repeatedly and resumes without overlapping requests', async () => {
  const scheduled = new Map<number, () => void>();
  let next = 0;
  let release: () => void = () => {};
  let calls = 0;
  const polling = startPolling(() => {
    calls++;
    return new Promise<void>((resolve) => { release = resolve; });
  }, () => 3000, {
    set: (fn) => { scheduled.set(++next, fn); return next; },
    clear: (id) => { scheduled.delete(id); },
  });
  assert.equal(calls, 1);
  polling.refresh();
  polling.refresh();
  assert.equal(calls, 1);
  release();
  await Promise.resolve();
  const tick = [...scheduled.values()][0];
  scheduled.clear();
  tick();
  assert.equal(calls, 2);
  polling.stop();
  release();
  await Promise.resolve();
  assert.equal(scheduled.size, 0);
});
