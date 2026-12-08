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

test('a slow poll schedules from completion and uses the latest activity delay', async () => {
  let scheduled: (() => void) | undefined;
  let scheduledDelay: number | undefined;
  let delay = 15000;
  let release: () => void = () => {};
  let calls = 0;
  const polling = startPolling(() => {
    calls++;
    return new Promise<void>((resolve) => { release = resolve; });
  }, () => delay, {
    set: (fn, ms) => { scheduled = fn; scheduledDelay = ms; return 1; },
    clear: () => { scheduled = undefined; },
  });
  assert.equal(calls, 1);
  assert.equal(scheduled, undefined, 'do not start another timer while a slow request is in flight');
  delay = 3000;
  release();
  await Promise.resolve();
  assert.equal(scheduledDelay, 3000);
  scheduled?.();
  assert.equal(calls, 2);
  polling.stop();
  release();
  await Promise.resolve();
  assert.equal(scheduled, undefined);
});
