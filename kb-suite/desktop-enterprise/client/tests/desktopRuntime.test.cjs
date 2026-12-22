'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const { EventEmitter, once } = require('node:events');
const WebSocket = require('ws');
const { setImmediate: tick } = require('node:timers/promises');
const { createDesktopRuntime } = require('../src/desktopRuntime.cjs');
const { createSidecarProxy } = require('../src/sidecar.cjs');
const { loadWorkspace } = require('../src/workspaceNavigation.cjs');

// Synthetic profiles and loopback addresses only. No external services are used.
const cloud = { mode: 'enterprise', enterpriseUrl: 'http://127.0.0.1:5299', desktopProfile: 'a'.repeat(64) };
const local = { ...cloud, mode: 'hybrid' };
const ready = { started: true, url: 'http://127.0.0.1:5173' };

function fixture(t, launch = async () => ready) {
  const calls = [];
  const proxy = createSidecarProxy({
    mode: cloud.mode, enterpriseUrl: cloud.enterpriseUrl,
    onAuthenticated: () => runtime.authenticated(),
    onWorkspaceReady: () => runtime.authenticated(),
    onAccountCleared: () => { void runtime.reset(); },
  });
  const runtime = createDesktopRuntime({
    sidecar: proxy,
    sidecarPort: 18999,
    createManager(profile) {
      let running = false;
      return {
        async startIfRequested({ signal }) {
          if (running) {
            calls.push('reuse');
            return { ...ready, reused: true };
          }
          calls.push('start-' + profile[0]);
          const result = await launch(signal);
          running = result.started;
          return result;
        },
        connectKnowledgeBase() { calls.push('connect'); },
        async stop() { running = false; calls.push('stop'); },
      };
    },
  });
  t.after(() => runtime.reset());
  const login = () => proxy.setAuth('synthetic-test', { user_id: 'operator_a' });
  function checkCloud() {
    const status = proxy.getStatus();
    assert.equal(status.mode, 'enterprise');
    assert.equal(status.localSwarmAlive, false);
    assert.equal(status.localSwarmUrl, '');
  }
  return { runtime, proxy, calls, login, checkCloud };
}

test('restored cloud mode waits for authentication and never activates local routes during startup', async (t) => {
  const { runtime, calls, login, checkCloud } = fixture(t);
  await runtime.configure(cloud);
  await tick();
  assert.deepEqual(calls, []);
  login();
  await tick();
  checkCloud();
  assert.equal(runtime.status, 'ready');
  assert.deepEqual(calls, ['start-a']);
});

test('cloud login is non-blocking and switching early joins the same startup', async (t) => {
  const started = Promise.withResolvers();
  const { runtime, calls, login, proxy, checkCloud } = fixture(t, () => started.promise);
  login();
  await runtime.configure(cloud);
  assert.equal(runtime.status, 'starting');
  const selecting = runtime.configure(local);
  checkCloud();
  started.resolve(ready);
  assert.equal((await selecting).started, true);
  assert.deepEqual(calls, ['start-a']);
  assert.equal(proxy.getStatus().localSwarmAlive, true);
  assert.equal(proxy.getStatus().mode, 'hybrid');
  await runtime.configure(cloud);
  checkCloud();
  assert.equal(runtime.status, 'ready');
  assert.equal((await runtime.configure(local)).reused, true);
  assert.deepEqual(calls, ['start-a', 'reuse']);
});

test('opt-out starts on demand and frees the local processes in cloud mode', async (t) => {
  const { runtime, calls, login, checkCloud } = fixture(t);
  login();
  const disabled = { ...cloud, prestartLocalAgent: false };
  await runtime.configure(disabled);
  assert.deepEqual(calls, []);
  await runtime.configure({ ...local, prestartLocalAgent: false });
  await runtime.configure(disabled);
  checkCloud();
  assert.deepEqual(calls, ['start-a', 'stop']);
  await runtime.configure(cloud);
  await tick();
  await runtime.configure(disabled);
  assert.equal(runtime.status, 'idle');
  assert.deepEqual(calls.slice(-2), ['start-a', 'stop']);
});

test('failed prestart leaves cloud usable and a user selection can retry', async (t) => {
  let attempts = 0;
  const { runtime, login, checkCloud } = fixture(t, async () => {
    if (!attempts++) throw new Error('synthetic launch failure');
    return ready;
  });
  login();
  await runtime.configure(cloud);
  await tick();
  assert.equal(runtime.status, 'failed');
  checkCloud();
  assert.equal((await runtime.configure(local)).started, true);
  assert.equal(attempts, 2);
});

test('logout aborts a pending selection and a late startup cannot reactivate routing', async (t) => {
  const pending = Promise.withResolvers();
  let signal;
  const { runtime, proxy, login, checkCloud, calls } = fixture(t, (controller) => {
    signal = controller;
    return pending.promise;
  });
  login();
  await runtime.configure(cloud);
  const switching = runtime.configure(local);
  proxy.clearAuth();
  assert.ok(signal.aborted);
  pending.resolve(ready);
  assert.equal((await switching).started, false);
  await runtime.reset();
  checkCloud();
  assert.equal(runtime.status, 'idle');
  assert.deepEqual(calls, ['start-a', 'stop']);
});

test('account or server changes stop the previous workspace before starting a new one', async (t) => {
  const { runtime, proxy, login, calls } = fixture(t);
  login();
  await runtime.configure(local);
  await runtime.configure({ ...local, desktopProfile: 'b'.repeat(64) });
  assert.deepEqual(calls, ['start-a', 'stop', 'start-b']);
  await runtime.configure({ ...cloud, enterpriseUrl: 'https://service.example.net' });
  await tick();
  assert.equal(calls.at(-1), 'stop');
  assert.equal(proxy.getStatus().authenticated, false);
  assert.equal(runtime.status, 'idle');
});

test('an invalid or absent desktop profile never starts a local process', async (t) => {
  const { runtime, login, calls } = fixture(t);
  login();
  for (const desktopProfile of ['', 'invalid']) {
    await runtime.configure({ ...cloud, desktopProfile });
    await runtime.configure({ ...local, desktopProfile });
  }
  assert.deepEqual(calls, []);
});

test('the knowledge connection waits for both login and a selected workspace', async (t) => {
  const server = new WebSocket.Server({ host: '127.0.0.1', port: 0 });
  await once(server, 'listening');
  const { runtime, proxy, calls, login } = fixture(t, async () => ({
    started: true, url: 'http://127.0.0.1:' + server.address().port,
  }));
  const port = await proxy.start(0);
  t.after(async () => {
    await proxy.stop();
    server.close();
  });
  login();
  await runtime.configure(local);
  assert.deepEqual(calls, ['start-a']);
  const client = new WebSocket('ws://127.0.0.1:' + port + '/ws?bot_id=assistant_a');
  t.after(() => client.terminate());
  await once(client, 'open');
  assert.deepEqual(calls, ['start-a', 'connect']);
});

test('the offline document is only valid when reopening a saved workspace', async () => {
  const webContents = new EventEmitter();
  const url = cloud.enterpriseUrl + '/';
  let status = 502;
  const win = {
    webContents,
    async loadURL(target) {
      // The navigation promise resolves even for an HTTP error document.
      webContents.emit('did-navigate', {}, target, status);
    },
  };
  await assert.rejects(loadWorkspace(win, url), /工作台加载失败/);
  await loadWorkspace(win, url, { allowOffline: true });
  status = 200;
  await loadWorkspace(win, url);
  win.loadURL = async () => { throw new Error('navigation aborted'); };
  await assert.rejects(loadWorkspace(win, url), /navigation aborted/);
  assert.equal(webContents.listenerCount('did-navigate'), 0);
});

test('replacing a workspace stops the old worker before startup and logout cancels the replacement', async (t) => {
  const pending = Promise.withResolvers();
  const { proxy, runtime, calls, login } = fixture(t, async () =>
    calls.filter(action => action === 'start-a').length === 1 ? ready : pending.promise);
  login();
  await runtime.configure(local);
  const starting = runtime.restartWorkspace();
  await tick();
  assert.deepEqual(calls, ['start-a', 'stop', 'start-a']);
  proxy.clearAuth();
  pending.resolve(ready);
  assert.equal((await starting).started, false);
  await runtime.reset();
  assert.equal(calls.at(-1), 'stop');
  assert.equal(proxy.getStatus().localSwarmAlive, false);
  assert.equal(runtime.status, 'idle');
});
