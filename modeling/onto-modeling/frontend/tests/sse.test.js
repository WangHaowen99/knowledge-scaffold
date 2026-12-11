import assert from 'node:assert/strict';
import test from 'node:test';
import { createVisibleStreamManager, EventStream, backoffDelay, createSSEParser, resumeQuery } from '../src/api/sse.js';

test('解析器：retry、id、多行 data、注释，跨分片拼接', () => {
  const p = createSSEParser();
  let frames = p.push('retry: 3000\n\nid: 15');
  assert.equal(p.retry, 3000);
  assert.deepEqual(frames, []);
  frames = p.push('32\ndata: {"a":\ndata: 1}\n\n: 注释\r\ndata: {"type":"ping"}\r\n\r\n');
  assert.deepEqual(frames, [{ id: '1532', data: '{"a":\n1}' }, { id: null, data: '{"type":"ping"}' }]);
});

test('resumeQuery：对话流用 after，项目流用 last_event_id', () => {
  assert.deepEqual(resumeQuery('conversation', 12), { after: 12 });
  assert.deepEqual(resumeQuery('project', 'e1.40'), { last_event_id: 'e1.40' });
  assert.deepEqual(resumeQuery('user', null), {});
});

test('退避：3s 起步翻倍，最长 30s', () => {
  assert.equal(backoffDelay(0), 0);
  assert.equal(backoffDelay(1), 3000);
  assert.equal(backoffDelay(2), 6000);
  assert.equal(backoffDelay(9), 30000);
});

// 一个可控的 SSE 响应：push 写帧，end 关流
function sseResponse() {
  let ctrl;
  const enc = new TextEncoder();
  const body = new ReadableStream({ start(c) { ctrl = c; } });
  return {
    res: new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }),
    push: (s) => ctrl.enqueue(enc.encode(s)),
    end: () => ctrl.close(),
  };
}
const frame = (id, type, data = {}) => `${id != null ? `id: ${id}\n` : ''}data: ${JSON.stringify({ id: id != null ? String(id) : undefined, type, data })}\n\n`;
const tick = (ms = 5) => new Promise((r) => setTimeout(r, ms));

test('可见标签管理器：后台不启动事件流，切到后台暂停，回到前台恢复，关闭后不再恢复', () => {
  const listeners = new Map();
  const target = {
    visibilityState: 'hidden',
    addEventListener: (name, fn) => listeners.set(name, fn),
    removeEventListener: (name, fn) => { if (listeners.get(name) === fn) listeners.delete(name); },
  };
  const calls = [];
  const manager = createVisibleStreamManager({
    target,
    createStream: () => ({ start: () => calls.push('start'), stop: () => calls.push('stop') }),
  });
  const close = manager.open({ kind: 'project' });
  assert.deepEqual(calls, []);

  target.visibilityState = 'visible';
  listeners.get('visibilitychange')();
  assert.deepEqual(calls, ['start']);
  listeners.get('visibilitychange')();
  assert.deepEqual(calls, ['start']);

  target.visibilityState = 'hidden';
  listeners.get('visibilitychange')();
  assert.deepEqual(calls, ['start', 'stop']);
  close();
  target.visibilityState = 'visible';
  listeners.get('visibilitychange')();
  assert.deepEqual(calls, ['start', 'stop', 'stop']);

  manager.dispose();
  assert.equal(listeners.has('visibilitychange'), false);
});

// 合成连接池：模拟 HTTP/1.1 同源最多六条连接，SSE 直到 abort 才释放名额。
function connectionPool(limit = 6) {
  let active = 0;
  const waiting = [];
  const responses = [];
  const pump = () => {
    while (active < limit && waiting.length) {
      const job = waiting.shift();
      if (job.signal?.aborted) continue;
      active += 1;
      job.active = true;
      if (job.stream) {
        const connection = sseResponse();
        job.connection = connection;
        responses.push(connection);
        job.resolve(connection.res);
      } else {
        job.resolve(new Response('{}'));
        active -= 1;
        job.active = false;
      }
    }
  };
  const fetchImpl = (url, { signal } = {}) => new Promise((resolve, reject) => {
    const job = { resolve, reject, signal, stream: url.startsWith('/events'), active: false };
    signal?.addEventListener('abort', () => {
      if (job.active) {
        active -= 1;
        job.active = false;
        job.connection?.end();
      }
      reject(new DOMException('Aborted', 'AbortError'));
      pump();
    }, { once: true });
    waiting.push(job);
    pump();
  });
  return { fetchImpl, responses, get active() { return active; } };
}

function visibilityTarget() {
  const target = new EventTarget();
  target.visibilityState = 'visible';
  target.change = (value) => {
    target.visibilityState = value;
    target.dispatchEvent(new Event('visibilitychange'));
  };
  return target;
}

test('三个页签的六条 SSE 会阻塞普通读取；切换页签释放名额并从游标补发', async (t) => {
  const pool = connectionPool();
  const tabs = Array.from({ length: 3 }, () => {
    const target = visibilityTarget();
    const manager = createVisibleStreamManager({ target });
    t.after(() => manager.dispose());
    const received = [];
    const urls = [];
    let resumed = 0;
    for (const kind of ['project', 'conversation']) {
      manager.open({
        kind,
        url: (query) => { urls.push({ kind, query }); return '/events'; },
        fetchImpl: pool.fetchImpl,
        onEvent: (event) => received.push(event.id),
        onResume: () => { resumed += 1; },
      });
    }
    return { target, manager, received, urls, get resumed() { return resumed; } };
  });
  await tick();
  assert.equal(pool.active, 6);
  pool.responses[4].push(frame('epoch.7', 'flow.updated'));
  pool.responses[5].push(frame(8, 'message.assistant'));
  await tick();

  let loaded = false;
  const read = pool.fetchImpl('/synthetic-table-comparison').then(() => { loaded = true; });
  await tick();
  assert.equal(loaded, false, '六条 SSE 占满时普通读取排队');

  tabs[0].target.change('hidden');
  tabs[1].target.change('hidden');
  await read;
  assert.equal(pool.active, 2);
  assert.equal(loaded, true);

  tabs[2].target.change('hidden');
  tabs[0].target.change('visible');
  await tick();
  assert.equal(pool.active, 2);
  assert.equal(tabs[0].resumed, 2);
  tabs[0].target.change('hidden');
  tabs[2].target.change('visible');
  await tick();
  assert.deepEqual(tabs[2].urls.slice(-2), [
    { kind: 'project', query: { last_event_id: 'epoch.7' } },
    { kind: 'conversation', query: { after: 8 } },
  ]);
  pool.responses.at(-2).push(frame('epoch.9', 'flow.updated'));
  pool.responses.at(-1).push(frame(8, 'message.assistant') + frame(10, 'message.assistant'));
  await tick();
  assert.deepEqual(tabs[2].received, ['epoch.7', '8', 'epoch.9', '10']);
  tabs.forEach(({ manager }) => manager.dispose());
  assert.equal(pool.active, 0);
});

test('页签在等待响应头时切到后台，立即取消排队请求，且不再自动重连', async (t) => {
  const target = visibilityTarget();
  const manager = createVisibleStreamManager({ target });
  t.after(() => manager.dispose());
  let signal;
  let opens = 0;
  manager.open({
    kind: 'project', url: () => '/events',
    fetchImpl: (url, init) => { opens += 1; signal = init.signal; return new Promise(() => {}); },
    onEvent() {}, heartbeatMs: 20,
  });
  target.change('hidden');
  assert.equal(signal.aborted, true);
  await tick(35);
  assert.equal(opens, 1);
});

test('快速切回后旧响应才到达：释放旧响应，不覆盖新连接或投递旧事件', async (t) => {
  const target = visibilityTarget();
  const manager = createVisibleStreamManager({ target });
  t.after(() => manager.dispose());
  let resolveFirst;
  let opens = 0;
  let cancelled = 0;
  let resumed = 0;
  const received = [];
  const current = sseResponse();
  manager.open({
    kind: 'project', url: () => '/events',
    fetchImpl: () => {
      opens += 1;
      return opens === 1 ? new Promise((resolve) => { resolveFirst = resolve; }) : Promise.resolve(current.res);
    },
    onEvent: (event) => received.push(event.id),
    onResume: () => { resumed += 1; },
  });
  target.change('hidden');
  target.change('visible');
  await tick();
  resolveFirst(new Response(new ReadableStream({ cancel() { cancelled += 1; } })));
  await tick();
  current.push(frame('epoch.2', 'flow.updated'));
  await tick();
  assert.equal(cancelled, 1);
  assert.equal(resumed, 1);
  assert.equal(opens, 2);
  assert.deepEqual(received, ['epoch.2']);
});

test('刷新令牌时切换标签：旧刷新失败不关闭已经恢复的新连接', async (t) => {
  const target = visibilityTarget();
  const manager = createVisibleStreamManager({ target });
  t.after(() => manager.dispose());
  let finishRefresh;
  let opens = 0;
  let authRequired = 0;
  let errorBodyCancelled = 0;
  let currentSignal;
  const statuses = [];
  manager.open({
    kind: 'project', url: () => '/events',
    fetchImpl: async (url, { signal }) => {
      opens += 1;
      if (opens === 1) return new Response(new ReadableStream({ cancel() { errorBodyCancelled += 1; } }), { status: 401 });
      currentSignal = signal;
      return sseResponse().res;
    },
    refresh: () => new Promise((resolve) => { finishRefresh = resolve; }),
    onEvent() {},
    onStatus: (status) => statuses.push(status),
    onAuthRequired: () => { authRequired += 1; },
  });
  await tick();
  assert.equal(typeof finishRefresh, 'function');
  target.change('hidden');
  target.change('visible');
  await tick();
  finishRefresh(false);
  await tick();
  assert.equal(errorBodyCancelled, 1);
  assert.equal(currentSignal.aborted, false);
  assert.equal(authRequired, 0);
  assert.equal(statuses.at(-1), 'open');
});

test('权限失败的流切换标签不重开；服务释放后也不重新注册连接', async (t) => {
  for (const status of [401, 403, 404]) {
    const target = visibilityTarget();
    const manager = createVisibleStreamManager({ target });
    t.after(() => manager.dispose());
    let opens = 0;
    manager.open({
      kind: 'project', url: () => '/events',
      fetchImpl: async () => { opens += 1; return new Response('{}', { status }); },
      refresh: async () => false, onEvent() {},
    });
    await tick();
    target.change('hidden');
    target.change('visible');
    await tick();
    assert.equal(opens, 1);
    manager.dispose();
    manager.open({ fetchImpl: () => { throw new Error('disposed manager reopened'); } });
    target.change('hidden');
    target.change('visible');
    assert.equal(opens, 1);
  }
});

test('响应头未返回也受连接超时保护，下一次连接能恢复', async (t) => {
  let opens = 0;
  let firstSignal;
  let timerId = 0;
  const callbacks = new Map();
  const timers = {
    setTimeout: (fn) => { const id = ++timerId; callbacks.set(id, fn); return id; },
    clearTimeout: (id) => callbacks.delete(id),
  };
  const runTimer = () => {
    const [id, fn] = callbacks.entries().next().value;
    callbacks.delete(id);
    fn();
  };
  const stream = new EventStream({
    kind: 'project', url: () => '/events', timers,
    fetchImpl: (url, { signal }) => {
      opens += 1;
      if (opens > 1) return Promise.resolve(sseResponse().res);
      firstSignal = signal;
      return new Promise((resolve, reject) => signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError'))));
    },
    onEvent() {},
  });
  t.after(() => stream.stop());
  stream.retryMs = 1;
  stream.start();
  runTimer(); // 响应头超时，取消第一次 fetch。
  await Promise.resolve();
  runTimer(); // 重连退避结束。
  await Promise.resolve();
  assert.equal(firstSignal.aborted, true);
  assert.equal(opens, 2);
});

test('对话流：断线后带 after=<最后 seq> 重连，回放的重复事件被丢弃，ping 不上抛', async () => {
  const urls = [];
  const conns = [];
  const got = [];
  const stream = new EventStream({
    kind: 'conversation',
    url: (q) => { urls.push(q); return `/x?after=${q.after ?? ''}`; },
    fetchImpl: async () => { const c = sseResponse(); conns.push(c); return c.res; },
    getToken: () => 't',
    onEvent: (e) => got.push(`${e.type}:${e.id ?? ''}`),
    heartbeatMs: 1000,
  });
  stream.retryMs = 10;
  stream.start();
  await tick();
  conns[0].push('retry: 10\n\n');
  conns[0].push(frame(1, 'message.user') + frame(null, 'ping') + frame(2, 'notice'));
  await tick();
  conns[0].end();
  await tick(40);
  assert.deepEqual(urls[1], { after: 2 });
  conns[1].push(frame(2, 'notice') + frame(3, 'card'));
  await tick();
  stream.stop();
  assert.deepEqual(got, ['message.user:1', 'notice:2', 'card:3']);
});

test('项目流：stream.reset 交给 onReset；带 Last-Event-ID 头重连', async () => {
  const conns = [];
  const headers = [];
  const resets = [];
  const stream = new EventStream({
    kind: 'project',
    url: (q) => `/p?last=${q.last_event_id ?? ''}`,
    fetchImpl: async (u, init) => { headers.push(init.headers['Last-Event-ID']); const c = sseResponse(); conns.push(c); return c.res; },
    onEvent: () => {},
    onReset: (d) => resets.push(d.resync),
    heartbeatMs: 1000,
  });
  stream.retryMs = 5;
  stream.start();
  await tick();
  conns[0].push(frame('e1.7', 'flow.updated') + frame(null, 'stream.reset', { reason: 'gap', resync: ['FL-01', 'IN-01'] }));
  await tick();
  conns[0].end();
  await tick(30);
  stream.stop();
  assert.deepEqual(resets, [['FL-01', 'IN-01']]);
  assert.equal(headers[0], undefined);
  assert.equal(headers[1], 'e1.7');
});

test('心跳超时：没有任何帧就重连', async (t) => {
  let opens = 0;
  let timerId = 0;
  const callbacks = new Map();
  const timers = {
    setTimeout: (fn) => { const id = ++timerId; callbacks.set(id, fn); return id; },
    clearTimeout: (id) => callbacks.delete(id),
  };
  const runTimer = () => {
    const [id, fn] = callbacks.entries().next().value;
    callbacks.delete(id);
    fn();
  };
  const stream = new EventStream({
    kind: 'user',
    url: () => '/u',
    fetchImpl: async () => { opens += 1; return sseResponse().res; },
    onEvent: () => {},
    heartbeatMs: 20,
    timers,
  });
  t.after(() => stream.stop());
  stream.retryMs = 1;
  stream.start();
  await Promise.resolve();
  runTimer(); // 心跳到期。
  runTimer(); // 重连退避结束。
  await Promise.resolve();
  assert.equal(opens, 2);
});

test('auth.expired：刷新令牌后立即重连；401 打开失败且刷新失败时停止', async () => {
  const conns = [];
  let refreshed = 0;
  const stream = new EventStream({
    kind: 'project',
    url: () => '/p',
    fetchImpl: async () => { const c = sseResponse(); conns.push(c); return c.res; },
    refresh: async () => { refreshed += 1; return true; },
    onEvent: () => {},
    heartbeatMs: 1000,
  });
  stream.start();
  await tick();
  conns[0].push(frame(null, 'auth.expired'));
  await tick(20);
  stream.stop();
  assert.equal(refreshed, 1);
  assert.equal(conns.length, 2);

  const statuses = [];
  let authRequired = 0;
  const s2 = new EventStream({
    kind: 'project',
    url: () => '/p',
    fetchImpl: async () => new Response('{}', { status: 401 }),
    refresh: async () => false,
    onEvent: () => {},
    onStatus: (s) => statuses.push(s),
    onAuthRequired: () => { authRequired += 1; },
  });
  s2.start();
  await tick(20);
  assert.equal(authRequired, 1);
  assert.equal(statuses.at(-1), 'failed');
});
