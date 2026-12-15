import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createFeedbackPoll } from '../src/feedbackPoll.js';

test('skip overlapping polls and resume on the next tick', async (t) => {
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const refresh = t.mock.fn(() => pending);
  const poll = createFeedbackPoll(refresh);
  const first = poll();
  await poll();
  assert.equal(refresh.mock.callCount(), 1);
  finish();
  await first;
  await poll();
  assert.equal(refresh.mock.callCount(), 2);
});
