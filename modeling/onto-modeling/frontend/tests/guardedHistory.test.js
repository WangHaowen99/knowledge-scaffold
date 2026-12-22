import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createNavigationGuard } from '../src/lib/navigationGuard.js';
import { createGuardedHistory } from '../src/lib/guardedHistory.js';

function browserHistory() {
  const entries = [{ hash: '#/projects', state: null }];
  let cursor = 0;
  const events = new Map();
  const tasks = [];
  const browser = {
    location: { get hash() { return entries[cursor].hash; } },
    addEventListener(name, callback) { events.set(name, callback); },
    history: {
      get state() { return entries[cursor].state; },
      replaceState(state, _, hash) { entries[cursor] = { state, hash: hash ?? entries[cursor].hash }; },
      pushState(state, _, hash) { entries.splice(++cursor, entries.length, { state, hash }); },
      go(delta) {
        tasks.push(() => {
          cursor += delta;
          events.get('popstate')?.();
          events.get('hashchange')?.();
        });
      },
    },
    flush() { while (tasks.length) tasks.shift()(); },
    entries,
    get cursor() { return cursor; },
  };
  return browser;
}

test('back cancellation restores the cursor; next back still opens versions', () => {
  const browser = browserHistory();
  const guard = createNavigationGuard();
  const router = createGuardedHistory(browser, guard);
  router.navigate('#/versions');
  router.navigate('#/studio');
  let allow = false;
  let prompts = 0;
  guard.register(() => { prompts++; return allow; });
  const original = structuredClone(browser.entries);
  browser.history.go(-1);
  browser.flush();
  assert.equal(browser.cursor, 2);
  assert.deepEqual(browser.entries, original);
  assert.equal(prompts, 1);
  allow = true;
  browser.history.go(-1);
  browser.flush();
  assert.equal(browser.location.hash, '#/versions');
  assert.equal(prompts, 2);
});

test('forward cancellation preserves both adjacent records and does not prompt during restoration', () => {
  const browser = browserHistory();
  const guard = createNavigationGuard();
  const router = createGuardedHistory(browser, guard);
  router.navigate('#/studio');
  router.navigate('#/versions');
  browser.history.go(-1);
  browser.flush();
  let prompts = 0;
  const unregister = guard.register(() => { prompts++; return false; });
  const original = structuredClone(browser.entries);
  browser.history.go(1);
  browser.flush();
  assert.equal(browser.cursor, 1);
  assert.deepEqual(browser.entries, original);
  assert.equal(prompts, 1);
  unregister();
  browser.history.go(1);
  browser.flush();
  assert.equal(browser.location.hash, '#/versions');
});
