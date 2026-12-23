const assert = require('node:assert/strict');
const { test } = require('node:test');
const vm = require('node:vm');
const esbuild = require(require.resolve('esbuild', { paths: [process.cwd()] }));

const code = esbuild.buildSync({
  entryPoints: ['src/services/liveTabs.ts'],
  bundle: true,
  external: ['react'],
  format: 'cjs',
  write: false,
}).outputFiles[0].text;

function harness() {
  const channels = new Set();
  const messages = [];
  let tick = 0;
  class Channel {
    constructor() { channels.add(this); }
    postMessage(data) {
      for (const target of channels) {
        if (target !== this) messages.push(() => {
          if (channels.has(target)) target.onmessage({ data });
        });
      }
    }
    close() { channels.delete(this); }
  }
  function flush() {
    for (let count = 0; messages.length; count++) {
      assert.ok(count < 100, 'coordination did not converge');
      messages.shift()();
    }
  }
  function open(hidden = false, channel = Channel) {
    const window = new EventTarget();
    const document = Object.assign(new EventTarget(), { hidden, hasFocus: () => !document.hidden });
    const context = { module: {}, require: () => ({}), window, document, BroadcastChannel: channel,
      performance: { timeOrigin: 0, now: () => ++tick } };
    vm.runInNewContext(code, context);
    const tab = { active: false, window, document };
    tab.stop = context.module.exports.trackLiveTab(active => { tab.active = active; });
    return tab;
  }
  return { channels, flush, open };
}

test('only one of five visible workbenches owns live subscriptions, even after simultaneous claims', () => {
  const { channels, flush, open } = harness();
  const tabs = Array.from({ length: 5 }, () => open());
  flush();
  assert.deepEqual(tabs.map(tab => tab.active), [false, false, false, false, true]);
  tabs[1].window.dispatchEvent(new Event('focus'));
  flush();
  assert.deepEqual(tabs.map(tab => tab.active), [false, true, false, false, false]);
  tabs[1].window.dispatchEvent(new Event('pagehide'));
  flush();
  assert.equal(tabs.filter(tab => tab.active).length, 1);
  assert.equal(tabs[1].active, false);
  tabs[1].window.dispatchEvent(new Event('pageshow'));
  flush();
  assert.equal(tabs[1].active, true);
  for (const tab of tabs) tab.stop();
  flush();
  assert.equal(channels.size, 0);
});

test('hidden tabs pause and resume without BroadcastChannel', () => {
  const { open } = harness();
  const tab = open(true, null);
  assert.equal(tab.active, false);
  tab.document.hidden = false;
  tab.document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(tab.active, true);
  tab.document.hidden = true;
  tab.document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(tab.active, false);
  tab.stop();
  tab.document.hidden = false;
  tab.window.dispatchEvent(new Event('focus'));
  assert.equal(tab.active, false);
});
