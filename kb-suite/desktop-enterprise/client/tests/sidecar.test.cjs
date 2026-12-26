'use strict';

const assert = require('node:assert/strict');
const http = require('node:http');
const test = require('node:test');
const WebSocket = require('ws');
const { createSidecarProxy, isEnterpriseOnlyPath, rewritePathForLocalSwarm } = require('../src/sidecar.cjs');

function listen(server) {
  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address();
      resolve(addr.port);
    });
  });
}

function request(port, method, path, body = null, headers = {}) {
  return new Promise((resolve, reject) => {
    const req = http.request({ hostname: '127.0.0.1', port, method, path, headers }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => resolve({
        status: res.statusCode,
        headers: res.headers,
        text: Buffer.concat(chunks).toString('utf-8'),
      }));
    });
    req.on('error', reject);
    if (body) req.write(body);
    req.end();
  });
}

test('sidecar routes enterprise auth/plugins to central server and injects cached JWT into /mcp/*', async () => {
  const seen = [];
  const enterpriseServer = http.createServer((req, res) => {
    seen.push({ target: 'enterprise', url: req.url, auth: req.headers.authorization || '' });
    if (req.url.startsWith('/idp/v1/auth/token')) {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ access_token: 'synthetic-jwt-123', refresh_token: 'synthetic-rt' }));
      return;
    }
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ from: 'enterprise', url: req.url, auth: req.headers.authorization || '' }));
  });
  const localSwarmServer = http.createServer((req, res) => {
    seen.push({ target: 'local', url: req.url });
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ from: 'local', url: req.url }));
  });

  const localWs = new WebSocket.Server({ server: localSwarmServer });
  const entPort = await listen(enterpriseServer);
  const localPort = await listen(localSwarmServer);
  const sidecar = createSidecarProxy({
    enterpriseUrl: `http://127.0.0.1:${entPort}`,
    localSwarmUrl: `http://127.0.0.1:${localPort}`,
    mode: 'hybrid',
  });
  sidecar.setLocalSwarmAlive(true);
  const sidecarPort = await sidecar.start(0);

  try {
    // 1. Login goes to enterprise and caches user JWT
    const loginRes = await request(sidecarPort, 'POST', '/idp/v1/auth/token?surface=user', 'username=demo&password=x');
    assert.equal(loginRes.status, 200);
    assert.equal(sidecar.getStatus().authenticated, true);

    // 2. Only the current worker can use the enterprise knowledge bridge.
    const client = new WebSocket('ws://127.0.0.1:' + sidecarPort + '/ws');
    await require('node:events').once(client, 'open');
    assert.equal((await request(sidecarPort, 'POST', '/mcp/', '{}')).status, 401);
    const mcpRes = await request(sidecarPort, 'POST', '/mcp/', '{}', {
      'Content-Type': 'application/json', authorization: 'Bearer ' + sidecar.modelSecret,
    });
    assert.equal(mcpRes.status, 200);
    assert.equal(JSON.parse(mcpRes.text).auth, 'Bearer synthetic-jwt-123');

    // 3. Enterprise application plugin RPC stays on enterprise even in hybrid mode
    const kbRes = await request(sidecarPort, 'POST', '/api/application-plugins/kb-manager/rpc', '{}');
    assert.equal(JSON.parse(kbRes.text).from, 'enterprise');

    // 4. Main-agent /gateway-api/sessions rewrites to /api/sessions and routes to local Swarm in hybrid mode
    const localRes = await request(sidecarPort, 'GET', '/gateway-api/sessions?user_id=u1');
    const localJson = JSON.parse(localRes.text);
    assert.equal(localJson.from, 'local');
    assert.equal(localJson.url, '/api/sessions?user_id=u1');

    // 5. Switching to enterprise mode routes /gateway-api/sessions to enterprise server
    sidecar.setConfig({ mode: 'enterprise' });
    const entSessionRes = await request(sidecarPort, 'GET', '/gateway-api/sessions');
    assert.equal(JSON.parse(entSessionRes.text).from, 'enterprise');

    // 6. Logout clears cached JWT
    await request(sidecarPort, 'POST', '/idp/v1/auth/logout', '{}');
    assert.equal(sidecar.getStatus().authenticated, false);
  } finally {
    await sidecar.stop();
    localWs.close();
    enterpriseServer.close();
    localSwarmServer.close();
  }
});

test('an unreachable workspace offers retry and offline logout while API errors remain JSON', async (t) => {
  const upstream = http.createServer((_req, res) => res.end('available'));
  const port = await listen(upstream);
  await new Promise(resolve => upstream.close(resolve));
  const proxy = createSidecarProxy({ enterpriseUrl: 'http://127.0.0.1:' + port });
  const local = await proxy.start(0);
  t.after(() => proxy.stop());
  const document = { 'Sec-Fetch-Dest': 'document' };
  const offline = await request(local, 'GET', '/', null, document);
  assert.equal(offline.status, 502);
  assert.match(offline.headers['content-type'], /^text\/html/);
  assert.match(offline.text, /href="\/__sidecar\/return-to-login"/);
  assert.match(offline.text, /href="\/"/);
  assert.doesNotMatch(offline.text, /ECONNREFUSED|127\.0\.0\.1/);
  const api = await request(local, 'GET', '/api/sessions');
  assert.equal(JSON.parse(api.text).error, 'sidecar_upstream_unavailable');
  const recovered = await listen(upstream);
  t.after(() => upstream.close());
  proxy.setConfig({ enterpriseUrl: 'http://127.0.0.1:' + recovered });
  assert.equal((await request(local, 'GET', '/', null, document)).text, 'available');
});

test('a delayed refresh cannot restore the previous account after local sign-out', async (t) => {
  const pending = Promise.withResolvers();
  const upstream = http.createServer((_req, res) => pending.resolve(res));
  const port = await listen(upstream);
  const proxy = createSidecarProxy({ enterpriseUrl: 'http://127.0.0.1:' + port });
  const local = await proxy.start(0);
  t.after(async () => { await proxy.stop(); upstream.close(); });
  proxy.setAuth('synthetic', { user_id: 'operator_a' });
  const refresh = request(local, 'POST', '/idp/v1/auth/refresh', '{}');
  const res = await pending.promise;
  proxy.clearAuth();
  res.setHeader('Set-Cookie', 'synthetic=expired');
  res.end(JSON.stringify({ access_token: 'synthetic' }));
  const reply = await refresh;
  assert.equal(reply.status, 401);
  assert.equal(reply.headers['set-cookie'], undefined);
  assert.equal(proxy.getStatus().authenticated, false);
});

test('path helpers classify enterprise vs local routes accurately', () => {
  assert.equal(isEnterpriseOnlyPath('/api/application-plugins/kb-manager/rpc'), true);
  assert.equal(isEnterpriseOnlyPath('/ws/plugins/da-analyst'), true);
  assert.equal(isEnterpriseOnlyPath('/mcp/'), true);
  assert.equal(isEnterpriseOnlyPath('/api/sessions'), false);
  assert.equal(rewritePathForLocalSwarm('/gateway-api/v1/chat'), '/api/v1/chat');
});

test('hybrid WebSocket sends project requests to the local Agent and quota requests to enterprise', async () => {
  const local = new WebSocket.Server({ host: '127.0.0.1', port: 0 });
  const enterprise = new WebSocket.Server({ host: '127.0.0.1', port: 0 });
  const getPort = (server) => new Promise((resolve) => server.once('listening', () => resolve(server.address().port)));
  const [localPort, enterprisePort] = await Promise.all([getPort(local), getPort(enterprise)]);
  for (const [upstream, name] of [[local, 'local'], [enterprise, 'enterprise']]) {
    upstream.on('connection', (socket, request) => {
      socket.on('message', (data) => {
        const { id, method } = JSON.parse(data);
        socket.send(JSON.stringify({ type: 'res', id, method, upstream: name, authenticated: request.headers.cookie === 'session=synthetic' }));
      });
    });
  }
  const proxy = createSidecarProxy({
    enterpriseUrl: `http://127.0.0.1:${enterprisePort}`,
    localSwarmUrl: `http://127.0.0.1:${localPort}`,
    mode: 'hybrid',
  });
  proxy.setLocalSwarmAlive(true);
  const port = await proxy.start(0);
  const client = new WebSocket(`ws://127.0.0.1:${port}/ws`, { headers: { Cookie: 'session=synthetic' } });

  try {
    const responses = await new Promise((resolve, reject) => {
      const received = [];
      const timeout = setTimeout(() => reject(new Error('Expected both WebSocket replies')), 3000);
      client.once('error', (err) => { clearTimeout(timeout); reject(err); });
      client.on('message', (data) => {
        received.push(JSON.parse(data));
        if (received.length === 2) {
          clearTimeout(timeout);
          resolve(received.sort((a, b) => a.id.localeCompare(b.id)));
        }
      });
      client.once('open', () => {
        client.send(JSON.stringify({ type: 'req', id: 'a', method: 'project.list' }));
        client.send(JSON.stringify({ type: 'req', id: 'b', method: 'team.quota.get' }));
      });
    });
    assert.deepEqual(responses.map(({ upstream, authenticated }) => [upstream, authenticated]), [
      ['local', false],
      ['enterprise', true],
    ]);
  } finally {
    client.terminate();
    await proxy.stop();
    for (const upstream of [local, enterprise]) {
      for (const socket of upstream.clients) socket.terminate();
      upstream.close();
    }
  }
});

test('hybrid routing keeps a new Jiuwen task local after a DeepAnalyze task', async () => {
  const local = new WebSocket.Server({ host: '127.0.0.1', port: 0 });
  const cloud = new WebSocket.Server({ host: '127.0.0.1', port: 0 });
  const { once } = require('node:events');
  await Promise.all([once(local, 'listening'), once(cloud, 'listening')]);
  for (const upstream of [local, cloud]) {
    upstream.on('connection', (socket) => {
      socket.on('message', (data) => {
        const { id, params } = JSON.parse(data);
        socket.send(JSON.stringify({
          type: 'res', id, ok: true, payload: { session_id: id, local: upstream === local, params },
        }));
      });
    });
  }
  const proxy = createSidecarProxy({
    enterpriseUrl: `http://127.0.0.1:${cloud.address().port}`,
    localSwarmUrl: `http://127.0.0.1:${local.address().port}`,
    mode: 'hybrid',
  });
  proxy.setLocalSwarmAlive(true);
  const client = new WebSocket(`ws://127.0.0.1:${await proxy.start(0)}/ws`);
  async function create(id, params) {
    const result = once(client, 'message', { signal: AbortSignal.timeout(3000) });
    client.send(JSON.stringify({ type: 'req', method: 'session.create', id, params }));
    return JSON.parse((await result)[0]).payload;
  }
  try {
    await once(client, 'open');
    const expert = await create('expert', { desktop_engine: 'deepanalyze', project_dir: 'workspace_demo' });
    assert.equal(expert.local, false);
    assert.deepEqual(expert.params, {});
    const group = await create('group', {
      desktop_expert_group: 'group', project_dir: 'workspace_demo', project_id: 'project_alpha', mode: 'team',
    });
    assert.equal(group.local, false);
    assert.deepEqual(group.params, { mode: 'team' });
    const primary = await create('primary', {
      previous_session_id: expert.session_id, project_dir: 'workspace_demo',
    });
    assert.equal(primary.local, true);
    assert.deepEqual(primary.params, {
      project_dir: 'workspace_demo', model_selection: { type: 'model', id: 'mdl_default_primary' },
    });
  } finally {
    client.terminate();
    await proxy.stop();
    for (const upstream of [local, cloud]) {
      for (const socket of upstream.clients) socket.terminate();
      upstream.close();
    }
  }
});

test('cloud expert sessions restore synthetic desktop model IDs before calling enterprise', async () => {
  const { once } = require('node:events');
  const local = new WebSocket.Server({ host: '127.0.0.1', port: 0 });
  const cloud = new WebSocket.Server({ host: '127.0.0.1', port: 0 });
  await Promise.all([once(local, 'listening'), once(cloud, 'listening')]);
  const catalog = [
    { model_name: 'synthetic-a', is_default: true },
    { model_name: 'synthetic-b', model_id: 'tpl_native_b', alias: 'second' },
  ];
  const cloudReceived = [];
  cloud.on('connection', socket => socket.on('message', raw => {
    const { id, method, params } = JSON.parse(raw);
    cloudReceived.push({ method, params });
    if (method === 'models.list') {
      socket.send(JSON.stringify({ type: 'res', id, ok: true, payload: { models: catalog } }));
      return;
    }
    if (method === 'session.create') {
      socket.send(JSON.stringify({ type: 'res', id, ok: true, payload: { session_id: 'expert_sess_1' } }));
      return;
    }
    socket.send(JSON.stringify({ type: 'res', id, ok: true, payload: params }));
  }));
  local.on('connection', socket => socket.on('message', raw => {
    const { id } = JSON.parse(raw);
    socket.send(JSON.stringify({ type: 'res', id, ok: true, payload: {} }));
  }));
  const proxy = createSidecarProxy({
    enterpriseUrl: `http://127.0.0.1:${cloud.address().port}`,
    localSwarmUrl: `http://127.0.0.1:${local.address().port}`,
    mode: 'hybrid',
  });
  proxy.setLocalSwarmAlive(true);
  const client = new WebSocket(`ws://127.0.0.1:${await proxy.start(0)}/ws`);
  let seq = 0;
  async function call(method, params = {}) {
    const id = `req_${++seq}`;
    const response = once(client, 'message', { signal: AbortSignal.timeout(3000) });
    client.send(JSON.stringify({ type: 'req', method, id, params }));
    return JSON.parse((await response)[0]);
  }
  try {
    await once(client, 'open');
    const { models } = (await call('models.list')).payload;
    assert.equal(models.length, 2);
    const noNativeIdSelection = { type: 'model', id: models[0].model_id };
    const nativeIdSelection = { type: 'model', id: models[1].model_id };
    assert.match(noNativeIdSelection.id, /^mdl_desktop_/);
    assert.match(nativeIdSelection.id, /^mdl_desktop_/);

    // Create a DeepAnalyze cloud expert session
    const created = await call('session.create', { desktop_engine: 'deepanalyze', model_name: 'synthetic-a' });
    assert.equal(created.ok, true);
    assert.equal(created.payload.session_id, 'expert_sess_1');

    // session.selection.set for a model without native model_id must not leak mdl_desktop_* to cloud
    cloudReceived.length = 0;
    const setRes = await call('session.selection.set', {
      session_id: 'expert_sess_1',
      model_selection: noNativeIdSelection,
    });
    assert.equal(setRes.ok, true);
    assert.equal(cloudReceived.length, 0);

    // chat.send for that model must restore model_name and drop synthetic model_selection
    const chatRes1 = await call('chat.send', {
      session_id: 'expert_sess_1',
      content: 'analyze',
      model_selection: noNativeIdSelection,
    });
    assert.equal(chatRes1.ok, true);
    assert.equal(cloudReceived.length, 1);
    assert.equal(cloudReceived[0].method, 'chat.send');
    assert.equal(cloudReceived[0].params.model_selection, undefined);
    assert.equal(cloudReceived[0].params.model_name, 'synthetic-a');

    // A model with a native model_id must restore the native model_id on both selection.set and chat.send
    cloudReceived.length = 0;
    assert.equal((await call('session.selection.set', {
      session_id: 'expert_sess_1',
      model_selection: nativeIdSelection,
    })).ok, true);
    assert.equal((await call('chat.send', {
      session_id: 'expert_sess_1',
      content: 'analyze again',
      model_selection: nativeIdSelection,
    })).ok, true);
    assert.deepEqual(cloudReceived[0].params.model_selection, { type: 'model', id: 'tpl_native_b' });
    assert.deepEqual(cloudReceived[1].params.model_selection, { type: 'model', id: 'tpl_native_b' });

    // Unknown synthetic desktop model ID fails cleanly instead of leaking to cloud
    cloudReceived.length = 0;
    const badRes = await call('chat.send', {
      session_id: 'expert_sess_1',
      content: 'stale',
      model_selection: { type: 'model', id: 'mdl_desktop_' + '0'.repeat(64) },
    });
    assert.equal(badRes.ok, false);
    assert.equal(badRes.code, 'MODEL_UNAVAILABLE');
    assert.equal(cloudReceived.length, 0);
  } finally {
    client.terminate();
    await proxy.stop();
    for (const upstream of [local, cloud]) {
      for (const socket of upstream.clients) socket.terminate();
      upstream.close();
    }
  }
});

test('local processing_status and metadata snapshots receive monotonic revisions when omitted by bundled runtime', async () => {
  const { once } = require('node:events');
  const local = new WebSocket.Server({ host: '127.0.0.1', port: 0 });
  const cloud = new WebSocket.Server({ host: '127.0.0.1', port: 0 });
  await Promise.all([once(local, 'listening'), once(cloud, 'listening')]);
  local.on('connection', socket => socket.on('message', raw => {
    const { id, method, params } = JSON.parse(raw);
    if (method === 'chat.send') {
      socket.send(JSON.stringify({
        type: 'event', event: 'chat.processing_status',
        payload: { session_id: params.session_id, is_processing: true },
      }));
      socket.send(JSON.stringify({
        type: 'event', event: 'chat.processing_status',
        payload: { session_id: params.session_id, is_processing: false, is_complete: true },
      }));
      // Already-versioned frames must pass through unchanged
      socket.send(JSON.stringify({
        type: 'event', event: 'chat.processing_status',
        payload: { session_id: params.session_id, is_processing: false, runtime_state_revision: 99 },
      }));
      // Legacy wire type must also be stamped
      socket.send(JSON.stringify({
        type: 'processing_status',
        payload: { session_id: params.session_id, is_processing: false },
      }));
      return;
    }
    if (method === 'session.get_metadata') {
      socket.send(JSON.stringify({
        type: 'res', id, ok: true,
        payload: { session_id: params.session_id, runtime: { is_processing: false } },
      }));
    }
  }));
  const proxy = createSidecarProxy({
    enterpriseUrl: `http://127.0.0.1:${cloud.address().port}`,
    localSwarmUrl: `http://127.0.0.1:${local.address().port}`,
    mode: 'hybrid',
  });
  proxy.setLocalSwarmAlive(true);
  const client = new WebSocket(`ws://127.0.0.1:${await proxy.start(0)}/ws`);
  const received = [];
  client.on('message', raw => received.push(JSON.parse(raw)));
  const waitCount = (n) => new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`expected ${n} frames, got ${received.length}`)), 3000);
    const check = () => {
      if (received.length >= n) {
        clearTimeout(timer);
        client.off('message', check);
        resolve();
      }
    };
    client.on('message', check);
    check();
  });
  try {
    await once(client, 'open');
    client.send(JSON.stringify({
      type: 'req', id: 'turn1', method: 'chat.send',
      params: { session_id: 'local_sess_rev', content: 'hi' },
    }));
    await waitCount(4);
    assert.equal(received[0].payload.is_processing, true);
    assert.equal(received[0].payload.runtime_state_revision, 1);
    assert.equal(received[1].payload.is_processing, false);
    assert.equal(received[1].payload.runtime_state_revision, 2);
    assert.equal(received[2].payload.runtime_state_revision, 99);
    assert.equal(received[3].payload.runtime_state_revision, 3);

    client.send(JSON.stringify({
      type: 'req', id: 'meta1', method: 'session.get_metadata',
      params: { session_id: 'local_sess_rev' },
    }));
    await waitCount(5);
    assert.equal(received[4].payload.runtime.revision, 4);
  } finally {
    client.terminate();
    await proxy.stop();
    for (const upstream of [local, cloud]) {
      for (const socket of upstream.clients) socket.terminate();
      upstream.close();
    }
  }
});

test('hybrid sessions keep the chosen Manager model and reject unavailable choices', async () => {
  const { once } = require('node:events');
  const local = new WebSocket.Server({ host: '127.0.0.1', port: 0 });
  const cloud = new WebSocket.Server({ host: '127.0.0.1', port: 0 });
  await Promise.all([once(local, 'listening'), once(cloud, 'listening')]);
  const catalog = [
    { model_name: 'synthetic-a', is_default: true },
    { model_name: 'synthetic-b', alias: 'second', api_base: 'https://service.example.net' },
  ];
  cloud.on('connection', socket => socket.on('message', raw => {
    const { id } = JSON.parse(raw);
    socket.send(JSON.stringify({ type: 'res', id, ok: true, payload: { models: catalog } }));
  }));
  const registered = [];
  local.on('connection', socket => socket.on('message', raw => {
    const { id, params, method } = JSON.parse(raw);
    if (method === 'models.upsert') registered.push(params.model);
    socket.send(JSON.stringify({ type: 'res', id, ok: true, payload: params }));
  }));
  const proxy = createSidecarProxy({
    enterpriseUrl: `http://127.0.0.1:${cloud.address().port}`,
    localSwarmUrl: `http://127.0.0.1:${local.address().port}`,
    mode: 'hybrid',
  });
  proxy.setLocalSwarmAlive(true);
  const client = new WebSocket(`ws://127.0.0.1:${await proxy.start(0)}/ws`);
  async function call(method, params = {}) {
    const response = once(client, 'message', { signal: AbortSignal.timeout(3000) });
    client.send(JSON.stringify({ type: 'req', method, id: method, params }));
    return JSON.parse((await response)[0]);
  }
  try {
    await once(client, 'open');
    const { models } = (await call('models.list')).payload;
    assert.equal(models.length, 2);
    assert.equal(models[1].api_base, undefined);
    const selection = { type: 'model', id: models[1].model_id };
    assert.notEqual(selection.id, models[0].model_id);
    assert.deepEqual((await call('session.create', { model_name: 'synthetic-b' })).payload.model_selection, selection);
    assert.deepEqual((await call('session.selection.set', { model_selection: selection })).payload.model_selection, selection);
    assert.deepEqual((await call('chat.send', { model_selection: selection })).payload.model_selection, selection);
    assert.equal((await call('chat.resume', { session_id: 'workspace_demo' })).payload.model_selection, undefined);
    assert.equal(registered.length, 1);
    assert.equal(registered[0].model_client_config.model_name, selection.id);
    assert.equal(registered[0].model_client_config.api_base, '${WORKSWARM_ENTERPRISE_API_BASE}');
    catalog.pop();
    await call('models.list');
    assert.equal((await call('session.create', { model_selection: selection })).code, 'MODEL_UNAVAILABLE');
  } finally {
    client.terminate();
    await proxy.stop();
    for (const upstream of [local, cloud]) {
      for (const socket of upstream.clients) socket.terminate();
      upstream.close();
    }
  }
});

// Synthetic catalogs and project. Exercise the bundled Agent path, including the login-time sync.
async function localProject(t, enterpriseReply, knowledgeReply = () => ({ status: 404 }), workspace = {}) {
  const { once } = require('node:events');
  const local = new WebSocket.Server({ host: '127.0.0.1', port: 0 });
  const server = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const data of req) chunks.push(data);
    const body = JSON.parse(Buffer.concat(chunks).toString());
    const reply = await knowledgeReply(req.url, body, req.headers.authorization === 'Bearer synthetic', req.headers);
    res.writeHead(reply.httpStatus || 200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify(reply));
  });
  const cloud = new WebSocket.Server({ server });
  const [, cloudPort] = await Promise.all([once(local, 'listening'), listen(server)]);
  const turns = [];
  const packages = [];
  const proxy = createSidecarProxy({
    enterpriseUrl: `http://127.0.0.1:${cloudPort}`,
    localSwarmUrl: `http://127.0.0.1:${local.address().port}`,
    builtinSkillsDir: __dirname,
    restartWorkspace: workspace.restartWorkspace,
    mode: 'hybrid',
  });
  cloud.on('connection', (socket, req) => socket.on('message', raw => {
    const { id, method, params } = JSON.parse(raw);
    if (method === 'plugin_packages.show') packages.push(params.id);
    const reply = enterpriseReply(method, params, req);
    if (reply) socket.send(JSON.stringify({ type: 'res', id, ok: true, ...reply }));
  }));
  local.on('connection', (socket, req) => socket.on('message', raw => {
    const { id, method, params } = JSON.parse(raw);
    assert.equal(req.headers.cookie, undefined);
    assert.equal(req.headers.authorization, undefined);
    if (method.startsWith('chat.')) turns.push({ method, params });
    const payload = method === 'skills.list' ? { skills: [] } : method === 'mcp.list' ? { items: [] } : {};
    socket.send(JSON.stringify({ type: 'res', id, ok: true, payload }));
  }));
  const port = await proxy.start(0);
  const client = new WebSocket(`ws://127.0.0.1:${port}/ws${workspace.query || ''}`, {
    headers: workspace.headers,
  });
  t.after(async () => {
    client.terminate();
    await proxy.stop();
    for (const upstream of [cloud, local]) {
      for (const socket of upstream.clients) socket.terminate();
      upstream.close();
    }
    server.close();
  });
  proxy.setLocalSwarmAlive(true);
  await once(client, 'open');
  const send = async (params, method = 'chat.send') => {
    const reply = once(client, 'message', { signal: AbortSignal.timeout(2500) });
    client.send(JSON.stringify({ type: 'req', method, id: method, params }));
    return JSON.parse((await reply)[0]);
  };
  const context = (method, kbs, headers = {}) => request(port, 'POST', cloudContextPath, JSON.stringify({
    session_id: projectTurn.session_id, method, ...(kbs && { body: { kbs } }),
  }), { 'content-type': 'application/json', authorization: 'Bearer synthetic', ...headers });
  return { send, turns, packages, proxy, port, context, client };
}

const projectTurn = {
  session_id: 'workspace_demo', project_id: 'project_alpha', project_dir: 'workspace_demo',
  content: '这目录下有几个文件夹', skills: [], plugin_names: ['agent-memory-plugin'], mcp: [],
};

const cloudContextPath = '/api/v1/user-console/kb-suite/knowledge-context';
const contextPath = '/desktop/v1/knowledge-context';
const searchPath = '/api/application-plugins/kb-manager/rpc';

test('local tasks can select and search a KB when the cloud only owns expert sessions', async (t) => {
  const expert = 'synthetic_expert';
  const refs = [{ kb_id: 'demo-a' }];
  const calls = [];
  const workspace = {
    query: '?user_id=operator_a&group_id=workspace_demo&bot_id=assistant_a',
    headers: { cookie: 'cluster_id=cluster_demo' },
  };
  const { context, send, turns, proxy, port } = await localProject(t, method => {
    if (method === 'session.create') return { payload: { session_id: expert } };
    return { ok: false };
  }, (url, body, signedIn, headers) => {
    assert.ok(signedIn);
    calls.push([url, body.method]);
    if (url === cloudContextPath) {
      return body.session_id === expert ? { status: 200, body: { kbs: [] } } : { httpStatus: 403 };
    }
    if (url === contextPath) {
      assert.equal(body.session_id, projectTurn.session_id);
      return { status: 200, body: { kbs: refs } };
    }
    assert.equal(url, searchPath);
    assert.equal(headers['x-cluster-id'], 'cluster_demo');
    assert.equal(headers.cookie, 'cluster_id=cluster_demo');
    assert.equal(headers['x-bot-id'], 'assistant_a');
    if (body.method === 'docs.list') {
      assert.equal(body.params.kb_id, 'demo-a');
      return { result: { total: 0, items: [] } };
    }
    assert.deepEqual(body.params.kb_ids, ['demo-a']);
    return { result: { items: [{ kb_id: 'demo-a', content: 'synthetic evidence' }] } };
  }, workspace);
  proxy.setAuth('synthetic', { user_id: 'operator_a' });
  const saved = await context('PUT', refs, { 'x-session-id': projectTurn.session_id });
  assert.equal(saved.status, 200);
  assert.ok((await send(projectTurn)).ok);
  assert.match(JSON.stringify(turns[0].params.metadata), /synthetic evidence/);
  const created = await send({ desktop_engine: 'deepanalyze' }, 'session.create');
  assert.equal(created.payload.session_id, expert);
  const remote = await request(port, 'POST', cloudContextPath, JSON.stringify({
    session_id: expert, method: 'GET',
  }), { authorization: 'Bearer synthetic', 'content-type': 'application/json' });
  assert.equal(remote.status, 200);
  proxy.setConfig({ mode: 'enterprise' });
  assert.equal((await context('GET')).status, 403);
  assert.deepEqual(calls.slice(0, 2), [[contextPath, 'PUT'], [contextPath, 'GET']]);
  assert.deepEqual(calls.slice(2, 4).sort(), [[searchPath, 'docs.list'], [searchPath, 'search']]);
  assert.deepEqual(calls.slice(4), [[cloudContextPath, 'GET'], [cloudContextPath, 'GET']]);
});

test('enterprise lookups and tool calls follow the selected instance and Agent', async (t) => {
  const seen = new Set();
  const scope = 'user_id=operator_a&group_id=workspace_demo&bot_id=assistant_a';
  const workspace = {
    query: '?' + scope + '&project_dir=project_alpha&provider=demo',
    headers: { cookie: 'theme=light; cluster_id=cluster_demo; preference=compact' },
  };
  const { proxy, send, port } = await localProject(t, (method, params, req) => {
    assert.equal(req.headers.cookie, 'cluster_id=cluster_demo');
    assert.equal(req.url, '/ws?' + scope);
    seen.add(method);
    if (method === 'models.list') return { payload: { models: [{ model_name: 'model_demo' }] } };
    if (method === 'skills.list') return { payload: { skills: [] } };
    if (method === 'mcp.list') return { payload: { items: [] } };
    return { payload: { package: { installed: true, skills: [{ id: 'guide' }] } } };
  }, (url, body, signedIn, headers) => {
    assert.ok(signedIn);
    assert.equal(headers.cookie, 'cluster_id=cluster_demo');
    assert.equal(headers['x-bot-id'], 'assistant_a');
    assert.equal(headers['x-group-id'], 'workspace_demo');
    assert.equal(headers['x-user-id'], 'operator_a');
    seen.add(url);
    return { status: 404 };
  }, workspace);
  proxy.setAuth('synthetic', { user_id: 'operator_a' });
  assert.ok((await send({ model_name: 'model_demo' }, 'session.create')).ok);
  assert.ok((await send({ ...projectTurn, plugin_names: ['extension_demo'] })).ok);
  for (const url of ['/desktop/v1/skills', '/desktop/v1/connectors/demo', '/desktop/v1/chat/completions']) {
    const reply = await request(port, 'POST', url, '{}', { authorization: 'Bearer ' + proxy.modelSecret });
    assert.equal(reply.status, 200);
    assert.ok(seen.has(url));
  }
  for (const name of ['models.list', 'skills.list', 'mcp.list', 'plugin_packages.show', contextPath]) {
    assert.ok(seen.has(name), name);
  }
});

test('switching workspaces discards the previous selection and late turns', async (t) => {
  const { once } = require('node:events');
  const seen = [];
  const { proxy, client, port, turns } = await localProject(t, (method, params, req) => {
    seen.push(req.headers.cookie);
    return { payload: { skills: [{ name: 'guide', installed: true, enabled: true }], items: [] } };
  }, undefined, { headers: { cookie: 'cluster_id=first' } });
  proxy.setAuth('synthetic', { user_id: 'operator_a' });
  const next = new WebSocket('ws://127.0.0.1:' + port + '/ws?bot_id=assistant_b', {
    headers: { cookie: 'cluster_id=second' },
  });
  t.after(() => next.terminate());
  await once(next, 'open');
  const closed = once(client, 'close', { signal: AbortSignal.timeout(3000) });
  client.send(JSON.stringify({ type: 'req', id: 'old', method: 'chat.send', params: projectTurn }));
  await closed;
  const result = once(next, 'message', { signal: AbortSignal.timeout(3000) });
  next.send(JSON.stringify({ type: 'req', id: 'new', method: 'chat.retry', params: { skills: ['guide'] } }));
  assert.ok(JSON.parse((await result)[0]).ok);
  assert.equal(turns.length, 1);
  assert.equal(seen.at(-1), 'cluster_id=second');
  proxy.clearAuth();
  proxy.setAuth('synthetic', { user_id: 'employee_0001' });
  const requestHeaders = { authorization: 'Bearer ' + proxy.modelSecret };
  assert.equal((await request(port, 'POST', '/desktop/v1/skills', '{}', requestHeaders)).status, 401);
});

test('late worker calls cannot follow a switch of instance or assistant', async (t) => {
  const { once } = require('node:events');
  const calls = [];
  const { proxy, port, send } = await localProject(t,
    () => ({ payload: { skills: [], items: [] } }),
    (url, body, signedIn, headers) => {
      calls.push([url, headers.cookie, headers['x-bot-id'], signedIn]);
      return { status: 200 };
    }, { query: '?bot_id=assistant_a', headers: { cookie: 'cluster_id=first' } });
  proxy.setAuth('synthetic', { user_id: 'operator_a' });
  const invoke = (key, url) => request(port, 'POST', url, '{}', { authorization: 'Bearer ' + key });
  const paths = ['/desktop/v1/chat/completions', '/desktop/v1/skills', '/desktop/v1/connectors/demo', '/mcp/'];
  assert.ok((await send({ content: 'synthetic task' })).ok);
  const connect = async (cluster, bot) => {
    const socket = new WebSocket('ws://127.0.0.1:' + port + '/ws?bot_id=' + bot, {
      headers: { cookie: 'cluster_id=' + cluster },
    });
    t.after(() => socket.terminate());
    await once(socket, 'open');
  };
  for (const [cluster, bot] of [['second', 'assistant_a'], ['second', 'assistant_b']]) {
    const old = proxy.modelSecret;
    await connect(cluster, bot);
    calls.length = 0;
    for (const path of paths) assert.equal((await invoke(old, path)).status, 401, path);
    assert.deepEqual(calls, []);
    const current = proxy.modelSecret;
    for (const path of paths) assert.equal((await invoke(current, path)).status, 200, path);
    assert.deepEqual(calls, paths.map(path => [path, 'cluster_id=' + cluster, bot, true]));
    await connect(cluster, bot);
    assert.ok(proxy.modelSecret === current);
  }
});

test('a switch aborts in-flight worker calls and does not accept a superseded startup', async (t) => {
  const { once } = require('node:events');
  const started = Promise.withResolvers();
  const release = Promise.withResolvers();
  const restarting = Promise.withResolvers();
  const late = Promise.withResolvers();
  let restarts = 0;
  const { proxy, port } = await localProject(t, () => ({ payload: { skills: [], items: [] } }), async () => {
    started.resolve();
    await release.promise;
    return { status: 200 };
  }, {
    headers: { cookie: 'cluster_id=first' },
    restartWorkspace() {
      restarts++;
      if (restarts === 1) {
        restarting.resolve();
        return late.promise;
      }
      return Promise.resolve({ started: restarts > 2, url: proxy.getStatus().localSwarmUrl });
    },
  });
  t.after(() => release.resolve());
  proxy.setAuth('synthetic', { user_id: 'operator_a' });
  const headers = { authorization: 'Bearer ' + proxy.modelSecret };
  const requestInProgress = request(port, 'POST', '/desktop/v1/chat/completions', '{}', headers);
  await started.promise;
  const connect = (cluster) => {
    const socket = new WebSocket('ws://127.0.0.1:' + port + '/ws', {
      headers: { cookie: 'cluster_id=' + cluster },
    });
    t.after(() => socket.terminate());
    return once(socket, 'open', { signal: AbortSignal.timeout(3000) }).then(() => socket);
  };
  const previous = assert.rejects(connect('second'), /socket hang up|ECONNRESET/);
  await restarting.promise;
  assert.equal((await requestInProgress).status, 401);
  release.resolve();
  assert.equal((await request(port, 'GET', '/api/sessions')).status, 503);
  await assert.rejects(connect('third'), /socket hang up|ECONNRESET/);
  const current = await connect('third');
  const reply = once(current, 'message', { signal: AbortSignal.timeout(3000) });
  current.send(JSON.stringify({ type: 'req', id: 'retry', method: 'chat.retry', params: {} }));
  assert.equal(JSON.parse((await reply)[0]).ok, true);
  const selected = proxy.getStatus().localSwarmUrl;
  late.resolve({ started: true, url: 'http://localhost' });
  await previous;
  assert.equal(proxy.getStatus().localSwarmUrl, selected);
  assert.equal(restarts, 3);
});

test('local chat searches the saved cloud selection and keeps unrelated results out of the model', async (t) => {
  const searches = [];
  const contexts = new Map();
  const { context, send, turns, proxy } = await localProject(t, () => ({ ok: false }), (url, body, signedIn) => {
    assert.ok(signedIn);
    if (url === contextPath) {
      if (body.method === 'PUT') contexts.set(body.session_id, body.body.kbs);
      return { status: 200, body: { kbs: contexts.get(body.session_id) || [] } };
    }
    assert.equal(url, searchPath);
    if (body.method === 'docs.list') return { result: { total: 0, items: [] } };
    searches.push(body);
    return { result: { items: [
      { kb_id: 'demo-a', folder_path: 'guides/start', title: '示例手册', content: '合成资料甲' },
      { kb_id: 'demo-a', folder_path: 'guides-old', content: '其他目录' },
      { kb_id: 'demo-b', content: '合成资料乙' },
    ] } };
  });
  proxy.setAuth('synthetic', { user_id: 'operator_a' });
  const select = kbs => context('PUT', kbs);
  const turn = { ...projectTurn, content: '手册写了什么？\n\n【上传文档】\nworkspace_demo/notes',
    metadata: { interaction_context: 'synthetic context' } };
  await select([{ kb_id: 'demo-a', folder: { path: 'guides' } }]);
  assert.equal((await send(turn)).ok, true);
  assert.deepEqual(searches, [{ method: 'search', params: { kb_ids: ['demo-a'], query: '手册写了什么？', top_k: 32 } }]);
  const first = turns[0].params;
  assert.equal(first.content, turn.content);
  assert.match(first.metadata.interaction_context, /synthetic context/);
  assert.match(JSON.stringify(first.metadata), /示例手册/);
  assert.match(JSON.stringify(first.metadata), /合成资料甲/);
  assert.doesNotMatch(JSON.stringify(first.metadata), /其他目录|合成资料乙/);
  await select([{ kb_id: 'demo-b' }]);
  assert.equal((await send(turn)).ok, true);
  assert.match(JSON.stringify(turns[1].params.metadata), /合成资料乙/);
  assert.doesNotMatch(JSON.stringify(turns[1].params.metadata), /合成资料甲/);
  await select([]);
  assert.equal((await send(turn)).ok, true);
  assert.deepEqual(turns[2].params.metadata, turn.metadata);
  assert.equal(searches.length, 2);
});

test('a local question waits for the selection to save and a concurrent refresh does not cancel search', { timeout: 5000 }, async (t) => {
  const saving = Promise.withResolvers();
  const releaseSave = Promise.withResolvers();
  const searching = Promise.withResolvers();
  const releaseSearch = Promise.withResolvers();
  const headers = { 'x-cluster-id': 'example', 'x-group-id': 'demo', 'x-bot-id': 'example', 'x-user-id': 'operator_a' };
  const refs = [{ kb_id: 'demo-a' }];
  const methods = [];
  const { context, send, turns, proxy } = await localProject(t, () => ({ ok: false }), async (url, body, _, req) => {
    methods.push(body.method);
    for (const [key, value] of Object.entries(headers)) assert.equal(req[key], value);
    if (body.method === 'PUT') {
      saving.resolve();
      await releaseSave.promise;
    }
    if (url === contextPath) return { status: 200, body: { kbs: refs } };
    searching.resolve();
    await releaseSearch.promise;
    return { result: { items: [] } };
  });
  proxy.setAuth('synthetic', { user_id: 'operator_a' });
  const save = context('PUT', refs, headers);
  await saving.promise;
  const answer = send(projectTurn);
  await new Promise(resolve => setTimeout(resolve, 25));
  assert.deepEqual(methods, ['PUT']);
  releaseSave.resolve();
  await save;
  await searching.promise;
  await context('GET', undefined, headers);
  releaseSearch.resolve();
  assert.equal((await answer).ok, true);
  const data = turns[0].params.metadata.mcp_app_contexts[0].structured_content;
  assert.deepEqual(data.knowledge_bases.map(({ kb_id }) => ({ kb_id })), refs);
  assert.ok(data.knowledge_bases[0].scope);
  assert.deepEqual(data.evidence, { status: 'ok', items: [] });
});

test('changing the selection while searching discards the old result', { timeout: 5000 }, async (t) => {
  const started = Promise.withResolvers();
  const finish = Promise.withResolvers();
  const { context, send, turns, proxy } = await localProject(t, () => ({ ok: false }), async (url, body) => {
    if (url === contextPath) return { status: 200, body: body.body ?? { kbs: [{ kb_id: 'demo-a' }] } };
    started.resolve();
    await finish.promise;
    return { result: { items: [{ kb_id: 'demo-a', content: 'stale synthetic evidence' }] } };
  });
  proxy.setAuth('synthetic', { user_id: 'operator_a' });
  const reply = send(projectTurn);
  await started.promise;
  await context('PUT', []);
  finish.resolve();
  assert.equal((await reply).code, 'KNOWLEDGE_UNAVAILABLE');
  assert.equal(turns.length, 0);
  assert.ok((await send(projectTurn)).ok);
  assert.equal(turns[0].params.metadata, undefined);
});

test('a new account loads its own selection even when the previous account cleared the same session', async (t) => {
  const { once } = require('node:events');
  const { context, turns, proxy, port } = await localProject(t, () => ({ ok: false }), (url, body, _, headers) => {
    if (body.method === 'PUT') return { status: 200, body: body.body };
    assert.equal(headers['x-bot-id'], 'example');
    if (url === contextPath) return { status: 200, body: { kbs: [{ kb_id: 'demo-b' }] } };
    return { result: { items: [{ kb_id: 'demo-b', content: 'new synthetic evidence' }] } };
  });
  proxy.setAuth('synthetic', { user_id: 'operator_a' });
  await context('PUT', [], { 'x-bot-id': 'old' });
  proxy.setAuth('synthetic', { user_id: 'employee_0001' });
  const next = new WebSocket('ws://127.0.0.1:' + port + '/ws?bot_id=example');
  t.after(() => next.terminate());
  await once(next, 'open');
  const answer = once(next, 'message', { signal: AbortSignal.timeout(2500) });
  next.send(JSON.stringify({ type: 'req', method: 'chat.send', id: 'next', params: projectTurn }));
  assert.ok(JSON.parse((await answer)[0]).ok);
  assert.match(JSON.stringify(turns[0].params.metadata), /new synthetic evidence/);
});

test('context outages allow plain project questions but report a failure for a selected base', async (t) => {
  let status = 503;
  const { context, send, turns, proxy } = await localProject(t, () => ({ ok: false }), (url, body) => {
    assert.equal(url, contextPath);
    if (body.method === 'PUT') return { status: 200, body: body.body };
    return { httpStatus: status, status: 503 };
  });
  proxy.setAuth('synthetic', { user_id: 'operator_a' });
  assert.equal((await send(projectTurn)).ok, true);
  status = 200;
  assert.equal((await send(projectTurn)).ok, true);
  await context('PUT', [{ kb_id: 'demo-b' }]);
  for (status of [503, 200]) assert.equal((await send(projectTurn)).code, 'KNOWLEDGE_UNAVAILABLE');
  await context('PUT', []);
  assert.equal((await send(projectTurn)).ok, true);
  assert.equal(turns.length, 3);
  assert.ok(turns.every(turn => !turn.params.metadata));
});

test('saved selection is restored per session and a failed search cannot masquerade as an empty result', async (t) => {
  const { send, turns, proxy } = await localProject(t, () => ({ ok: false }), (url, body) => {
    if (url === contextPath) return body.session_id === projectTurn.session_id
      ? { status: 200, body: { kbs: [{ kb_id: 'demo-b' }] } } : { status: 404 };
    return { httpStatus: 503, error: 'synthetic upstream detail' };
  });
  proxy.setAuth('synthetic', { user_id: 'operator_a' });
  const failure = await send(projectTurn);
  assert.equal(failure.ok, false);
  assert.match(failure.error, /知识库/);
  assert.doesNotMatch(failure.error, /synthetic/);
  assert.equal(turns.length, 0);
  assert.equal((await send({ ...projectTurn, session_id: 'another' })).ok, true);
  assert.equal(turns.length, 1);
});

test('a project question uses local memory without looking it up as an enterprise extension', async (t) => {
  const { send, turns, packages, proxy } = await localProject(t, method => {
    if (method === 'skills.list') return { payload: { skills: [] } };
    if (method === 'mcp.list') return { payload: { items: [{ name: 'demo', connected: true }] } };
    return { payload: { package: { installed: false } } };
  });
  proxy.setAuth('synthetic', { user_id: 'operator_a' });
  assert.equal((await send(projectTurn)).ok, true);
  assert.deepEqual(packages, []);
  assert.deepEqual(turns[0].params.plugin_names, projectTurn.plugin_names);
  assert.equal(turns[0].params.project_dir, projectTurn.project_dir);
  assert.equal(turns[0].params.content, projectTurn.content);
  assert.ok(!turns[0].params.mcp.includes('demo'));
  const removed = await send({ ...projectTurn, plugin_names: ['agent-memory-plugin', 'removed'] });
  assert.match(removed.error, /所选扩展已移除/);
  assert.deepEqual(packages, ['removed']);
  assert.equal(turns.length, 1);
});

test('catalog errors leave plain local turns usable but block unverified enterprise selections', async (t) => {
  const { send, turns, proxy } = await localProject(t, method => method === 'skills.list'
    ? { payload: { skills: [] } } : { ok: false });
  assert.equal((await send(projectTurn)).ok, false);
  proxy.setAuth('synthetic', { user_id: 'operator_a' });
  for (const method of ['chat.send', 'chat.resume', 'chat.retry', 'chat.regenerate']) {
    const restored = { ...projectTurn, mcp: ['kb-service', 'enterprise-skills'] };
    assert.equal((await send(restored, method)).ok, true);
    assert.deepEqual(turns.at(-1).params.mcp, ['kb-service']);
  }
  for (const selection of [{ skills: ['demo'] }, { plugin_names: ['demo'] }, { mcp: ['demo'] }]) {
    assert.equal((await send({ ...projectTurn, ...selection })).ok, false);
  }
  assert.equal(turns.length, 4);
});

test('a stalled skills catalog cannot delay local project chat', async (t) => {
  const { send, turns, proxy } = await localProject(t, () => null);
  proxy.setAuth('synthetic', { user_id: 'operator_a' });
  const { session_id, project_dir, content } = projectTurn;
  assert.equal((await send({ session_id, project_dir, content })).ok, true);
  assert.deepEqual(turns[0].params.mcp, ['kb-service']);
});

test('an account change during connection cannot mark a bridge ready for the next account', async () => {
  const { reconcileConnectors } = require('../src/enterpriseCapabilities.cjs');
  const catalog = async () => ({ ok: true, payload: { items: [] } });
  const registered = new Set();
  for (const changeDuring of ['mcp.register_custom', 'mcp.connect']) {
    let current = true;
    const local = async (method) => {
      assert.equal(current, true);
      if (method === changeDuring) current = false;
      return catalog();
    };
    await assert.rejects(reconcileConnectors(
      catalog, local, registered, 'http://127.0.0.1', 'synthetic', () => current,
    ), /account changed/);
    assert.equal(registered.size, 0);
  }
});

test('enterprise skills and knowledge use the original query without loading other connectors', async (t) => {
  const queries = [];
  const { send, turns, packages, proxy } = await localProject(t, method => {
    if (method === 'skills.list') {
      return { payload: { skills: [{ name: 'demo', installed: true, enabled: true }] } };
    }
    if (method === 'mcp.list') {
      return { payload: { items: [{ name: 'selected', connected: true }, { name: 'other', connected: true }] } };
    }
    return { payload: { package: {
      installed: true, skills: [{ id: 'example' }], mcps: [{ kind: 'connector', id: 'selected' }],
    } } };
  }, (url, body) => {
    if (url === contextPath) return { status: 200, body: { kbs: [{ kb_id: 'demo-a' }] } };
    if (body.method === 'docs.list') return { result: { total: 0, items: [] } };
    queries.push(body.params.query);
    const items = Array.from({ length: 8 }, (_, i) => ({
      kb_id: 'demo-a', title: '合成文档' + i, content: '示例'.repeat(1500),
    }));
    return { result: { items } };
  });
  proxy.setAuth('synthetic', { user_id: 'operator_a' });
  const mixed = {
    ...projectTurn, skills: ['demo'], plugin_names: ['agent-memory-plugin', 'extension_demo'], mcp: ['selected'],
  };
  assert.equal((await send(mixed)).ok, true);
  assert.deepEqual(packages, ['extension_demo']);
  assert.deepEqual(turns[0].params.plugin_names, ['agent-memory-plugin']);
  assert.deepEqual(turns[0].params.mcp, ['selected', 'kb-service', 'enterprise-skills']);
  assert.deepEqual(turns[0].params.skills, []);
  assert.match(turns[0].params.content, /"name":"demo"/);
  assert.match(turns[0].params.content, /"extension":"extension_demo","name":"example"/);
  assert.deepEqual(queries, [projectTurn.content]);
  const [entry] = turns[0].params.metadata.mcp_app_contexts;
  assert.ok(Buffer.byteLength(JSON.stringify(entry)) < 32 * 1024);
  assert.equal(entry.structured_content.evidence.status, 'partial');
  assert.equal(entry.structured_content.evidence.items[0].title, '合成文档0');
  assert.equal((await send({ ...projectTurn, mcp: ['missing'] })).ok, false);
  assert.equal((await send({ ...projectTurn, skills: ['disabled'] })).ok, false);
  assert.equal((await send({ ...projectTurn, plugin_names: [] })).ok, true);
  assert.equal(turns.length, 2);
  assert.deepEqual(turns[1].params.plugin_names, []);
  assert.deepEqual(turns[1].params.mcp, ['kb-service', 'enterprise-skills']);
});

test('default sidebar keeps cloud experts on reload, explicit projects stay local', { timeout: 9500 }, async () => {
  const { once } = require('node:events');
  const local = new WebSocket.Server({ host: '127.0.0.1', port: 0 });
  const cloud = new WebSocket.Server({ host: '127.0.0.1', port: 0 });
  await Promise.all([once(local, 'listening'), once(cloud, 'listening')]);
  const hits = [];
  let delayCloud = false;
  let delayed;
  for (const upstream of [local, cloud]) {
    upstream.on('connection', socket => socket.on('message', raw => {
      const { id, method, params } = JSON.parse(raw);
      const remote = upstream === cloud;
      hits.push({ remote, method, params });
      const sessions = remote ? [
        { session_id: 'ordinary', updated_at: '2026-01-04' },
        { session_id: 'expert_demo', updated_at: '2026-01-03', runtime_agent_template_name: 'deepanalyze' },
        { session_id: 'team_demo', updated_at: '2026-01-02', agent_group_name: 'project_alpha' },
      ] : [
        { session_id: 'local_demo', updated_at: '2026-01-01' },
        { session_id: 'team_demo', updated_at: '2026-01-01' },
      ];
      const payload = method === 'session.get_metadata' ? { remote } : { sessions, total: sessions.length };
      const send = () => socket.send(JSON.stringify({ type: 'res', ok: true, id, payload }));
      if (remote && delayCloud) delayed = send;
      else send();
    }));
  }
  const proxy = createSidecarProxy({
    mode: 'hybrid',
    enterpriseUrl: 'http://127.0.0.1:' + cloud.address().port,
    localSwarmUrl: 'http://127.0.0.1:' + local.address().port,
  });
  proxy.setLocalSwarmAlive(true);
  const client = new WebSocket('ws://127.0.0.1:' + await proxy.start(0) + '/ws');
  let requestId = 0;
  const query = async (method, params) => {
    hits.length = 0;
    const id = String(++requestId);
    const answer = once(client, 'message');
    client.send(JSON.stringify({ type: 'req', id, method, params }));
    const result = JSON.parse((await answer)[0]);
    assert.equal(result.id, id);
    return result.payload;
  };
  try {
    await once(client, 'open');
    const all = { limit: 10, work_mode: 'work' };
    const sidebar = { ...all, project_id: 'default' };
    const merged = ['expert_demo', 'team_demo', 'local_demo'];
    for (const [method, params] of [['project.get_sessions', sidebar], ['session.list', all]]) {
      const result = await query(method, params);
      assert.deepEqual(result.sessions.map(row => row.session_id), merged);
      assert.equal(result.total, 3);
      assert.deepEqual(hits.find(h => h.remote), { remote: true, method: 'session.list', params: all });
      assert.deepEqual(hits.find(h => !h.remote), { remote: false, method, params });
    }
    assert.equal((await query('session.get_metadata', { session_id: 'expert_demo' })).remote, true);
    assert.equal((await query('session.get_metadata', { session_id: 'ordinary' })).remote, false);
    for (const [method, params] of [
      ['project.get_sessions', { ...all, project_id: 'project_alpha' }],
      ['project.get_sessions', { ...sidebar, project_dir: 'workspace_demo' }],
      ['session.list', { ...all, project_id: 'project_alpha' }],
      ['project.pinned_sessions', {}],
    ]) {
      await query(method, params);
      assert.deepEqual(hits, [{ remote: false, method, params }]);
    }
    delayCloud = true;
    const partial = await query('project.get_sessions', sidebar);
    assert.deepEqual(partial.sessions.map(row => row.session_id), ['local_demo', 'team_demo']);
    delayCloud = false;
    delayed();
    const refreshed = await query('project.get_sessions', sidebar);
    assert.deepEqual(refreshed.sessions.map(row => row.session_id), merged);
  } finally {
    client.terminate();
    await proxy.stop();
    for (const server of [local, cloud]) {
      for (const socket of server.clients) socket.terminate();
      server.close();
    }
  }
});

test('sidecar rejects DNS-rebound hosts, cross-site requests, and empty enterpriseUrl safely', async (t) => {
  const { once } = require('node:events');
  const upstream = http.createServer((_req, res) => res.end('ok'));
  const upPort = await listen(upstream);
  const proxy = createSidecarProxy({ enterpriseUrl: `http://127.0.0.1:${upPort}` });
  const port = await proxy.start(0);
  t.after(async () => {
    await proxy.stop();
    upstream.close();
  });

  // Wrong Host (DNS rebinding) rejected on HTTP and WebSocket even when Origin matches Host
  const reboundHttp = await request(port, 'GET', '/__sidecar/status', null, {
    Host: `rebound.example.com:${port}`,
    Origin: `http://rebound.example.com:${port}`,
  });
  assert.equal(reboundHttp.status, 403);

  const crossOriginHttp = await request(port, 'GET', '/__sidecar/status', null, {
    Origin: 'https://other.example.com',
  });
  assert.equal(crossOriginHttp.status, 403);

  const crossSiteHttp = await request(port, 'POST', '/api/sessions', '{}', {
    'Sec-Fetch-Site': 'cross-site',
  });
  assert.equal(crossSiteHttp.status, 403);

  await assert.rejects(
    () => new Promise((resolve, reject) => {
      const ws = new WebSocket(`ws://127.0.0.1:${port}/ws`, {
        headers: { Host: `rebound.example.com:${port}`, Origin: `http://rebound.example.com:${port}` },
      });
      ws.once('open', () => { ws.terminate(); resolve(); });
      ws.once('unexpected-response', (_req, res) => reject(new Error(`HTTP ${res.statusCode}`)));
      ws.once('error', reject);
    }),
    /HTTP 403/,
  );

  // Valid loopback request succeeds, and clearing enterpriseUrl returns 503 instead of crashing
  assert.equal((await request(port, 'GET', '/__sidecar/status')).status, 200);
  proxy.setConfig({ enterpriseUrl: '' });
  assert.equal((await request(port, 'GET', '/')).status, 503);
  assert.equal((await request(port, 'POST', '/idp/v1/auth/me', '{}')).status, 503);
  assert.equal((await request(port, 'GET', '/__sidecar/status')).status, 200);
});

test('switching instances via jiuwenclaw_id isolates worker and triggers restart failure callback', async (t) => {
  const { once } = require('node:events');
  const failed = [];
  let allowRestart = true;
  const { proxy, port } = await localProject(t, () => ({ payload: { skills: [], items: [] } }),
    () => ({ status: 200 }),
    {
      query: '?jiuwenclaw_id=inst_a&bot_id=assistant_a',
      restartWorkspace: async () => allowRestart
        ? { started: true, url: proxy.getStatus().localSwarmUrl }
        : { started: false, url: '', reason: 'launch failed' },
    });
  // Verify jiuwenclaw_id switch rotates modelSecret
  const firstSecret = proxy.modelSecret;
  const second = new WebSocket(`ws://127.0.0.1:${port}/ws?jiuwenclaw_id=inst_b&bot_id=assistant_a`);
  t.after(() => second.terminate());
  await once(second, 'open');
  assert.notEqual(proxy.modelSecret, firstSecret);

  // Verify onWorkspaceRestartFailed fires when restartWorkspace fails
  const proxy2 = createSidecarProxy({
    enterpriseUrl: proxy.getStatus().enterpriseUrl,
    localSwarmUrl: proxy.getStatus().localSwarmUrl,
    mode: 'hybrid',
    restartWorkspace: async () => ({ started: false, url: '', reason: 'synthetic fail' }),
    onWorkspaceRestartFailed: (res) => failed.push(res.reason),
  });
  proxy2.setLocalSwarmAlive(true);
  const port2 = await proxy2.start(0);
  t.after(() => proxy2.stop());
  const wsA = new WebSocket(`ws://127.0.0.1:${port2}/ws?jiuwenclaw_id=inst_a`);
  t.after(() => wsA.terminate());
  await once(wsA, 'open');
  await assert.rejects(() => {
    const wsB = new WebSocket(`ws://127.0.0.1:${port2}/ws?jiuwenclaw_id=inst_b`);
    t.after(() => wsB.terminate());
    return once(wsB, 'open', { signal: AbortSignal.timeout(3000) });
  }, /socket hang up|ECONNRESET/);
  assert.deepEqual(failed, ['synthetic fail']);
});

// A synthetic enterprise exposing only the existing HTTP API, never a cloud MCP endpoint.
async function knowledgeFixture(t, rpc, selections) {
  const calls = [];
  const byId = selections || new Map([[projectTurn.session_id, [{ kb_id: 'demo-a' }]]]);
  const workspace = { query: '?user_id=operator_a&group_id=workspace_demo&bot_id=assistant_a',
    headers: { cookie: 'cluster_id=cluster_demo' } };
  const task = await localProject(t, () => ({ ok: false }), async (url, body, signedIn, headers) => {
    assert.ok(signedIn);
    if (url === contextPath) {
      if (body.method === 'PUT') byId.set(body.session_id, body.body.kbs);
      return { status: 200, body: { kbs: byId.get(body.session_id) || [] } };
    }
    assert.equal(url, searchPath);
    assert.equal(headers['x-bot-id'], 'assistant_a');
    assert.equal(headers['x-cluster-id'], 'cluster_demo');
    calls.push(body);
    const result = await rpc(body.method, body.params);
    return result === undefined ? { httpStatus: 503 } : { result };
  }, workspace);
  task.proxy.setAuth('synthetic', { user_id: 'operator_a' });
  const path = require('../src/knowledgeTools.cjs').KNOWLEDGE_TOOLS_PATH;
  const post = (body, secret = task.proxy.modelSecret) => request(task.port, 'POST', path, JSON.stringify(body),
    { authorization: 'Bearer ' + secret, 'content-type': 'application/json' });
  const call = async (name, args) => {
    const res = await post({ jsonrpc: '2.0', id: 1, method: 'tools/call', params: { name, arguments: args } });
    assert.equal(res.status, 200);
    const reply = JSON.parse(res.text);
    if (reply.error || reply.result?.isError) return null;
    return JSON.parse(reply.result.content[0].text);
  };
  const ask = async (session_id = projectTurn.session_id) => {
    const response = await task.send({ ...projectTurn, session_id, content: '知识库中有哪些文档？' });
    assert.equal(response.ok, true);
    return task.turns.at(-1).params.metadata?.mcp_app_contexts?.[0]?.structured_content;
  };
  return { ...task, byId, calls, post, call, ask };
}

test('local knowledge tools enumerate and read files with no server MCP and no matching search snippets', async t => {
  const doc = { id: 'doc-a', kb_id: 'demo-a', file_name: '合成手册.txt', parse_status: 'completed' };
  const { post, call, ask, calls } = await knowledgeFixture(t, (method, params) => {
    if (method === 'search') return { items: [] };
    if (method === 'docs.list') return { total: 21, items: [doc] };
    if (method === 'docs.get') return doc;
    if (method === 'docs.chunks') return { total: 2, items: [{ seq: 0, content: '合成正文' }] };
  });
  assert.equal((await post({}, 'wrong')).status, 401);
  const init = await post({ jsonrpc: '2.0', id: 0, method: 'initialize' });
  assert.ok(JSON.parse(init.text).result.capabilities.tools);
  assert.equal((await post({ jsonrpc: '2.0', method: 'notifications/initialized' })).status, 202);
  const tools = JSON.parse((await post({ jsonrpc: '2.0', id: 1, method: 'tools/list' })).text).result.tools;
  assert.deepEqual(tools.map(tool => tool.name), ['list_selected_documents', 'search_knowledge', 'read_document']);
  assert.equal(calls.length, 0);
  const data = await ask();
  assert.equal(data.documents.total, 21);
  assert.equal(data.documents.pages[0].items[0].name, doc.file_name);
  assert.deepEqual(data.evidence.items, []);
  const { scope } = data.knowledge_bases[0];
  assert.equal(data.documents.pages[0].scope, scope);
  const second = await call('list_selected_documents', { scope, offset: 20, limit: 1, query: '手册' });
  assert.equal(second.total, 21);
  assert.equal(second.next_offset, null);
  assert.deepEqual(calls.at(-1).params, { kb_id: 'demo-a', offset: 20, limit: 1, include_summary: false, q: '手册' });
  const page = await call('read_document', { scope, doc_id: doc.id, limit: 1 });
  assert.equal(page.items[0].content, '合成正文');
  assert.equal(page.next_offset, 1);
  const count = calls.length;
  for (const bad of [{ scope, limit: 51 }, { scope, offset: -1 }, { scope, kb_id: 'demo-b' }, { scope: 'invalid' }]) {
    assert.equal(await call('list_selected_documents', bad), null);
  }
  assert.equal(await call('read_document', { scope, doc_id: '../invalid' }), null);
  assert.equal(await call('docs.delete', { scope }), null);
  assert.equal(calls.length, count);
});

test('nested folder selections count once, filter search hits and check membership before fetching text', async t => {
  const refs = ['guide', 'guide/sub', 'guide'].map(path => ({ kb_id: 'demo-a', folder: { path } }));
  const inside = { id: 'doc-a', kb_id: 'demo-a', folder_path: 'guide/sub', title: '合成文档' };
  const outside = { ...inside, folder_path: 'guide-other', title: '无关文件' };
  let moved = false;
  const { ask, call, calls } = await knowledgeFixture(t, (method, params) => {
    if (method === 'docs.list') {
      assert.equal(params.folder, 'guide');
      assert.equal(params.recursive, true);
      return { total: 1, items: [moved ? outside : inside] };
    }
    if (method === 'search') return { items: [
      { ...outside, content: '不可用资料' }, { ...inside, content: '合成资料' },
    ] };
    if (method === 'docs.get') return moved ? outside : inside;
  }, new Map([[projectTurn.session_id, refs]]));
  const data = await ask();
  assert.equal(data.documents.total, 1);
  assert.equal(data.knowledge_bases.length, 1);
  assert.doesNotMatch(JSON.stringify(data), /无关文件|不可用资料/);
  const { scope } = data.knowledge_bases[0];
  const result = await call('search_knowledge', { scope, query: '合成' });
  assert.equal(result.items.length, 1);
  assert.equal(result.items[0].excerpt, '合成资料');
  moved = true;
  assert.equal(await call('read_document', { scope, doc_id: 'doc-a' }), null);
  assert.equal(await call('list_selected_documents', { scope }), null);
  assert.ok(!calls.some(c => c.method === 'docs.chunks'));
});

test('tool scopes stay separate across tasks and expire after selection changes and logout', async t => {
  const selected = new Map([[projectTurn.session_id, [{ kb_id: 'demo-a' }]], ['second', [{ kb_id: 'demo-b' }]]]);
  const { ask, call, context, calls, proxy } = await knowledgeFixture(t, (method, params) => {
    if (method === 'search') return { items: [] };
    if (method === 'docs.list') return { items: [], total: params.kb_id === 'demo-a' ? 3 : 8 };
  }, selected);
  const first = (await ask()).knowledge_bases[0].scope;
  const second = (await ask('second')).knowledge_bases[0].scope;
  assert.notEqual(first, second);
  const list = scope => call('list_selected_documents', { scope });
  assert.equal((await list(first)).total, 3);
  assert.equal((await list(second)).total, 8);
  assert.equal(await call('list_selected_documents', { scope: first, session_id: 'second' }), null);
  await context('PUT', []);
  assert.equal(await list(first), null);
  assert.equal((await list(second)).total, 8);
  selected.set('second', [{ kb_id: 'demo-c' }]);
  const count = calls.length;
  assert.equal(await list(second), null);
  assert.equal(calls.length, count);
  const third = (await ask('second')).knowledge_bases[0].scope;
  proxy.clearAuth();
  assert.equal((await request(proxy.server.address().port, 'POST', '/__sidecar/knowledge-tools', '{}',
    { authorization: 'Bearer ' + proxy.modelSecret })).status, 401);
  assert.ok(third);
});

test('inventory is usable when full text search fails and unknown counts are not reported as zero', async t => {
  const { ask, call } = await knowledgeFixture(t, method => {
    if (method === 'docs.list') return { items: [{ id: 'doc-a', kb_id: 'demo-a', title: '合成文件' }] };
  });
  const data = await ask();
  assert.equal(data.evidence.status, 'unavailable');
  assert.equal(data.documents.total, null);
  assert.equal(data.documents.pages[0].items[0].name, '合成文件');
  assert.equal(await call('search_knowledge', { scope: data.knowledge_bases[0].scope, query: '合成' }), null);
});

test('a delayed document read is discarded if its task changes selection', async t => {
  const started = Promise.withResolvers();
  const release = Promise.withResolvers();
  const { ask, call, context } = await knowledgeFixture(t, async method => {
    if (method === 'search') return { items: [] };
    if (method === 'docs.list') return { total: 1, items: [{ id: 'doc-a', kb_id: 'demo-a' }] };
    if (method === 'docs.get') return { id: 'doc-a', kb_id: 'demo-a' };
    if (method === 'docs.chunks') {
      started.resolve();
      await release.promise;
      return { total: 1, items: [{ content: '过期的合成内容' }] };
    }
  });
  const scope = (await ask()).knowledge_bases[0].scope;
  const pending = call('read_document', { scope, doc_id: 'doc-a' });
  await started.promise;
  await context('PUT', [{ kb_id: 'demo-b' }]);
  release.resolve();
  assert.equal(await pending, null);
});

test('combined inventory avoids double counting, and unavailable scopes stay unknown', async t => {
  const refs = [{ kb_id: 'demo-a', folder: { path: 'first' } }, { kb_id: 'demo-a' },
    { kb_id: 'demo-b', folder: { path: 'first' } }, { kb_id: 'demo-b', folder: { path: 'second' } }];
  let offline = false;
  const { ask, call } = await knowledgeFixture(t, (method, params) => {
    if (method === 'search') return { items: [] };
    if (method === 'docs.list') {
      if (offline && params.folder === 'second') return undefined;
      return { total: params.kb_id === 'demo-a' ? 10 : 2, items: [
        { id: 'demo-doc', kb_id: params.kb_id, folder_path: params.folder || '', file_name: '合成资料' },
      ] };
    }
  }, new Map([[projectTurn.session_id, refs]]));
  const first = await ask();
  assert.equal(first.knowledge_bases.length, 3);
  assert.equal(first.documents.total, 14);
  offline = true;
  const next = await ask();
  assert.equal(next.documents.total, null);
  assert.equal(next.documents.pages[2].status, 'unavailable');
  assert.equal(await call('list_selected_documents', { scope: first.knowledge_bases[0].scope }), null);
  assert.equal((await call('list_selected_documents', { scope: next.knowledge_bases[0].scope })).total, 10);
});

test('a large inventory stays under the model limit and points to its first omitted document', async t => {
  const { ask, turns } = await knowledgeFixture(t, method => {
    if (method === 'search') return { items: [] };
    if (method === 'docs.list') return { total: 20, items: Array.from({ length: 20 }, (_, i) => ({
      kb_id: 'demo-a', id: 'doc-' + i, file_name: '合成文件'.repeat(65), folder_path: '路径'.repeat(180),
    })) };
  });
  const { documents } = await ask();
  const page = documents.pages[0];
  assert.ok(page.items.length > 0 && page.items.length < 20);
  assert.equal(page.next_offset, page.items.length);
  assert.equal(documents.total, 20);
  assert.ok(Buffer.byteLength(JSON.stringify(turns[0].params.metadata.mcp_app_contexts[0])) < 32 * 1024);
});

test('requestHubPublishTicket exchanges the cached Bearer token and returns null when unsupported or signed out', async (t) => {
  const seen = [];
  let replyStatus = 200;
  const ticket = 't'.repeat(43);
  const enterprise = http.createServer((req, res) => {
    seen.push({ method: req.method, url: req.url, auth: req.headers.authorization || '', cookie: req.headers.cookie || '' });
    if (replyStatus !== 200) return res.writeHead(replyStatus).end();
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ ticket }));
  });
  const entPort = await listen(enterprise);
  t.after(() => enterprise.close());
  const sidecar = createSidecarProxy({ enterpriseUrl: `http://127.0.0.1:${entPort}`, mode: 'enterprise' });
  // Signed out: never calls the server.
  assert.equal(await sidecar.requestHubPublishTicket(), null);
  assert.equal(seen.length, 0);
  // Signed in: sends Bearer token without cookies and returns the issued ticket.
  sidecar.setAuth('synthetic-token', { user_id: 'operator_a' });
  assert.equal(await sidecar.requestHubPublishTicket(), ticket);
  assert.deepEqual(seen, [{
    method: 'POST', url: '/hub-sso/desktop-publish-ticket', auth: 'Bearer synthetic-token', cookie: '',
  }]);
  // Legacy server returning 404 yields null so caller falls back to /profile/publish.
  replyStatus = 404;
  assert.equal(await sidecar.requestHubPublishTicket(), null);
});
