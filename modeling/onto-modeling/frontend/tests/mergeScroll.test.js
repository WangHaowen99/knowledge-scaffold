import assert from 'node:assert/strict';
import test from 'node:test';
import { linkMergeScroll } from '../src/lib/packageCompareView.js';

function syntheticScroller() {
  const listeners = new Map();
  return {
    scrollTop: 0,
    scrollLeft: 0,
    addEventListener(name, callback) { listeners.set(name, callback); },
    removeEventListener(name) { listeners.delete(name); },
    emit(name) { listeners.get(name)?.(); },
    listenerCount(name) { return listeners.has(name) ? 1 : 0; },
  };
}

test('right MergeView scroller drives both vertical and horizontal left scrolling', () => {
  const right = syntheticScroller();
  const left = syntheticScroller();
  right.scrollTop = 120;
  right.scrollLeft = 24;
  const unlink = linkMergeScroll(right, left);
  assert.equal(left.scrollTop, 120);
  assert.equal(left.scrollLeft, 24);

  right.scrollTop = 360;
  right.scrollLeft = 48;
  right.emit('scroll');
  assert.equal(left.scrollTop, 360);
  assert.equal(left.scrollLeft, 48);

  unlink();
  right.scrollTop = 999;
  right.emit('scroll');
  assert.equal(left.scrollTop, 360);
  assert.equal(right.listenerCount('scroll'), 0);
});

test('missing MergeView scrollers produce a safe no-op cleanup', () => {
  assert.doesNotThrow(() => linkMergeScroll(null, null)());
});
