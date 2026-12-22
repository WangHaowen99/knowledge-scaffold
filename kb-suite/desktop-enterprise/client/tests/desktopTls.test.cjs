'use strict';

// All identities and keys are synthetic. Generate a fresh CA and server certificate
// in the OS temp directory and remove both after the tests.
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { generateKeyPairSync, sign, X509Certificate } = require('node:crypto');
const { once } = require('node:events');
const fs = require('node:fs');
const https = require('node:https');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const WebSocket = require('ws');
const { redeemDesktopKey, parseDesktopKey, signInWithPassword } = require('../src/desktopLogin.cjs');
const { tlsOptions, restoreTrust } = require('../src/desktopTls.cjs');
const { createSidecarProxy } = require('../src/sidecar.cjs');
const { connectRpc } = require('../src/enterpriseCapabilities.cjs');
const { createKnowledgeLookup, CONTEXT_PATH } = require('../src/enterpriseKnowledge.cjs');

test('remote HTTP requires consent before password or signed key login and cannot carry TLS trust', async () => {
  const origin = 'http://192.0.2.10:5299';
  const subject = 'employee_0001';
  const credentials = { enterpriseUrl: origin, username: subject, password: 'synthetic' };
  const pair = generateKeyPairSync('rsa', { modulusLength: 2048 });
  const encode = data => Buffer.from(JSON.stringify(data)).toString('base64url');
  const claims = { typ: 'desktop_login', aud: 'workswarm-desktop', sub: subject, server: origin };
  const signed = encode({ alg: 'RS256' }) + '.' + encode(claims);
  const key = signed + '.' + sign('RSA-SHA256', Buffer.from(signed), pair.privateKey).toString('base64url');
  const calls = [];
  const request = async (url, options) => {
    calls.push([url, options.redirect]);
    return { ok: true, text: async () => pair.publicKey.export({ format: 'pem', type: 'spki' }),
      json: async () => ({ user_id: subject, access_token: 'synthetic', refresh_token: 'synthetic' }) };
  };
  await assert.rejects(redeemDesktopKey(key, request, () => false), /取消/);
  await assert.rejects(signInWithPassword(credentials, request, () => false), /取消/);
  assert.equal(calls.length, 0);
  const allow = async url => url === origin;
  assert.equal((await signInWithPassword(credentials, request, allow)).origin, origin);
  assert.equal((await redeemDesktopKey(key, request, allow)).trust, null);
  assert.deepEqual(calls, ['/idp/v1/auth/token?surface=user', '/idp/v1/auth/me',
    '/desktop/v1/auth/public-key', '/desktop/v1/auth/redeem'].map(path => [origin + path, 'error']));
  const invalid = extra => encode({ alg: 'RS256' }) + '.' + encode({ ...claims, ...extra }) + '.AA';
  assert.throws(() => parseDesktopKey(invalid({ desktop_v: 2, ca_der: 'invalid' })), /证书/);
  for (const server of ['ftp://example.com', 'http://0.0.0.0', 'http://[::]', origin + '/path',
    'https://example.com:0', 'http://user@example.com', origin + '?q', origin + '#fragment']) {
    assert.throws(() => parseDesktopKey(invalid({ server })), /地址/);
  }
});

function syntheticDeployment(dir, subjectAltName = 'IP:127.0.0.1') {
  const run = (...args) => execFileSync('openssl', args, { cwd: dir, stdio: 'pipe' });
  fs.writeFileSync(path.join(dir, 'openssl.cnf'), '[req]\ndistinguished_name = dn\n[dn]\n');
  fs.writeFileSync(path.join(dir, 'leaf.cnf'), `subjectAltName=${subjectAltName}\nextendedKeyUsage=serverAuth\n`);
  const common = ['-config', 'openssl.cnf', '-new', '-nodes', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256'];
  run('req', ...common, '-x509', '-days', '1', '-subj', '/CN=Synthetic CA',
    '-addext', 'basicConstraints=critical,CA:true', '-keyout', 'root.key', '-out', 'root.crt');
  run('req', ...common, '-subj', '/CN=Synthetic Leaf', '-keyout', 'leaf.key', '-out', 'leaf.csr');
  run('x509', '-req', '-in', 'leaf.csr', '-CA', 'root.crt', '-CAkey', 'root.key',
    '-set_serial', '2', '-days', '1', '-extfile', 'leaf.cnf', '-out', 'leaf.crt');
  const read = (name) => fs.readFileSync(path.join(dir, name));
  return { cert: read('leaf.crt'), key: read('leaf.key'), ca: new X509Certificate(read('root.crt')).raw.toString('base64') };
}

for (const version of [2, 3]) {
  test(`desktop v${version} verifies HTTPS login, proxy, WSS and RPC against the deployment CA`, async (t) => {
    await verifyDeployment(t, version);
  });
}

async function verifyDeployment(t, version) {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'desktop-synthetic-'));
  t.after(() => fs.rmSync(tmp, { recursive: true, force: true }));
  const { key, cert, ca } = syntheticDeployment(tmp, version === 3 ? 'DNS:desktop.example.org' : undefined);
  const signing = generateKeyPairSync('rsa', { modulusLength: 2048 });
  const subject = 'employee_0001';
  let exchanges = 0;
  const app = https.createServer({ key, cert }, (req, res) => {
    if (req.url === '/desktop/v1/auth/public-key') {
      res.end(signing.publicKey.export({ format: 'pem', type: 'spki' }));
    } else if (req.url === '/desktop/v1/auth/redeem') {
      exchanges++;
      req.resume();
      res.end(JSON.stringify({ user_id: subject, access_token: 'synthetic', refresh_token: 'synthetic' }));
    } else if (req.url === CONTEXT_PATH || req.url === '/api/application-plugins/kb-manager/rpc') {
      req.resume();
      assert.equal(req.headers.authorization, 'Bearer synthetic');
      res.end(JSON.stringify(req.url === CONTEXT_PATH
        ? { status: 200, body: { kbs: [{ kb_id: 'demo' }] } }
        : { result: { items: [{ kb_id: 'demo', content: 'synthetic evidence' }] } }));
    } else res.end('synthetic workspace');
  });
  const sockets = new WebSocket.Server({ server: app });
  sockets.on('connection', (ws) => ws.on('message', data => {
    const { id } = JSON.parse(data);
    ws.send(JSON.stringify({ type: 'res', id, ok: true }));
  }));
  app.listen(0, '127.0.0.1');
  await once(app, 'listening');
  t.after(() => {
    for (const ws of sockets.clients) ws.terminate();
    sockets.close();
    app.close();
  });
  const origin = 'https://127.0.0.1:' + app.address().port;
  const encode = obj => Buffer.from(JSON.stringify(obj)).toString('base64url');
  function issue(extra = {}) {
    const payload = { typ: 'desktop_login', aud: 'workswarm-desktop', sub: subject,
      server: origin, desktop_v: version, ca_der: ca, ...extra };
    const signed = encode({ alg: 'RS256' }) + '.' + encode(payload);
    return signed + '.' + sign('RSA-SHA256', Buffer.from(signed), signing.privateKey).toString('base64url');
  }
  const raw = issue();
  const pem = ['-----BEGIN WORKSWARM DESKTOP KEY-----', Buffer.from(raw).toString('base64'),
    '-----END WORKSWARM DESKTOP KEY-----'].join('\r\n');
  const login = await redeemDesktopKey(pem);
  const trust = restoreTrust(origin, JSON.parse(JSON.stringify(login.trust)));
  if (version === 3) {
    assert.equal(trust.version, 3);
    await assert.rejects(redeemDesktopKey(issue({ desktop_v: 2 })), /证书/);
    assert.throws(() => parseDesktopKey(issue({ server: 'https://bad..example.net' })), /证书/);
    const dns = require('node:dns');
    const lookup = dns.lookup;
    t.mock.method(dns, 'lookup', (host, options, callback) => {
      if (host !== 'service.example.net') return lookup(host, options, callback);
      return lookup('127.0.0.1', options, callback);
    });
    const domain = origin.replace('127.0.0.1', 'service.example.net');
    const loginByName = await redeemDesktopKey(issue({ server: domain }));
    assert.equal(loginByName.origin, domain);
    assert.throws(() => tlsOptions(loginByName.trust, origin), /地址/);
    const rpc = await connectRpc(domain.replace('https:', 'wss:') + '/ws', {}, client => client('skills.list'), loginByName.trust);
    assert.equal(rpc.ok, true);
  }
  assert.equal((await redeemDesktopKey(raw)).origin, origin);
  const successfulLogins = version === 3 ? 3 : 2;
  assert.equal(exchanges, successfulLogins);
  assert.throws(() => parseDesktopKey(issue({ exp: 1 })), /过期/);
  assert.throws(() => parseDesktopKey(issue({ ca_der: 'bad' })), /证书/);
  assert.throws(() => tlsOptions(trust, 'https://service.example.net'), /地址/);
  assert.throws(() => restoreTrust('https://service.example.net', trust), /更改/);
  await assert.rejects(redeemDesktopKey(issue({ server: origin.replace('127.0.0.1', 'localhost') })), /证书|无法连接/);
  await assert.rejects(redeemDesktopKey(raw.replace(/\.[^.]+$/, '.AA')), /不匹配/);
  await assert.rejects(redeemDesktopKey(issue({ ca_der: undefined, desktop_v: undefined })), /证书|无法连接/);
  assert.equal(exchanges, successfulLogins);
  const proxy = createSidecarProxy({ enterpriseUrl: origin, deploymentTrust: trust, mode: 'enterprise' });
  const port = await proxy.start(0);
  t.after(() => proxy.stop());
  const entry = 'http://127.0.0.1:' + port;
  assert.equal(await (await fetch(entry)).text(), 'synthetic workspace');
  const client = new WebSocket(entry.replace('http:', 'ws:') + '/ws');
  await once(client, 'open');
  client.send(JSON.stringify({ id: 'demo' }));
  const [frame] = await once(client, 'message', { signal: AbortSignal.timeout(4000) });
  assert.equal(JSON.parse(frame).id, 'demo');
  client.terminate();
  const result = await connectRpc(origin.replace('https:', 'wss:') + '/ws', {}, rpc => rpc('skills.list'), trust);
  assert.equal(result.ok, true);
  const turn = { session_id: 'workspace_demo' };
  await createKnowledgeLookup().prepare(turn, {
    origin, trust, token: 'synthetic', signal: AbortSignal.timeout(4000), current: () => true, content: 'synthetic',
  });
  assert.match(JSON.stringify(turn.metadata), /synthetic evidence/);
  proxy.clearAuth();
  assert.equal((await fetch(entry)).status, 502);
}
