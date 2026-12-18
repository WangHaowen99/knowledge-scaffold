import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createNavigationGuard } from '../src/lib/navigationGuard.js';

test('cancelled navigation preserves the editor route for assistant, menu and history destinations', () => {
  for (const destination of ['#/assistant', '#/projects', '#/previous']) {
    const guard = createNavigationGuard();
    guard.initialize('#/editor');
    let restored;
    guard.register(() => false);
    assert.equal(guard.accept(destination, (hash) => { restored = hash; }), false);
    assert.equal(restored, '#/editor');
    assert.equal(guard.accept('#/editor', () => assert.fail('same route')), true);
  }
});

test('approved navigation prompts once across multiple route subscribers; unregister removes protection', () => {
  const guard = createNavigationGuard();
  guard.initialize('#/editor');
  let prompts = 0;
  const unregister = guard.register(() => { prompts++; return true; });
  assert.equal(guard.accept('#/assistant', () => {}), true);
  assert.equal(guard.accept('#/assistant', () => {}), true);
  assert.equal(prompts, 1);
  unregister();
  assert.equal(guard.accept('#/projects', () => {}), true);
  assert.equal(prompts, 1);
});
