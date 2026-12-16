import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { createBody } from '../src/pages/create/createBody.js';

// 执行页面实际提交函数，控制 API 完成与路由卸载的时序，无需真实建项。
const source = readFileSync(new URL('../src/pages/create/CreatePage.jsx', import.meta.url), 'utf8');
const start = source.indexOf('  const create = async () => {');
const end = source.indexOf('\n  const nameHint', start);
assert.ok(start >= 0 && end > start);
const handler = source.slice(start, end);

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function setup({ inheritance = null, files = [] } = {}) {
  const request = deferred();
  const init = deferred();
  const calls = [];
  const routes = [];
  const busy = [];
  const notices = [];
  const ctx = {
    submittingRef: { current: false }, mountedRef: { current: true }, uploading: false,
    name: 'project_alpha', goal: 'synthetic goal', starts: ['upload'], files,
    industries: [], systems: [], caps: {}, engine: 'claude', buildMode: 'L2', schemaMode: 'free',
    deterministicMissingCodegen: false, deterministicRequires: null, inheritance,
    conflict: false, chk: null, createBody,
    setStep() {}, setNameTouched() {}, setBusy: (v) => busy.push(v),
    toast: (msg) => notices.push(msg), errorText: (e) => e.message,
    pagePath: (page, id) => `${page}/${id}`, navigate: (path) => routes.push(path),
    api: {
      createProject: (body) => { calls.push(['normal', body]); return request.promise; },
      createDependencyProject: (body) => { calls.push(['inheritance', body]); return request.promise; },
      sendCommand: () => init.promise,
    },
  };
  const create = new Function(...Object.keys(ctx), `${handler}\nreturn create;`)(...Object.values(ctx));
  return { ctx, create, request, init, calls, routes, busy, notices };
}

for (const withMaterials of [false, true]) {
  test(`创建进行中及成功跳转前只提交一次（资料=${withMaterials}）`, async () => {
    const s = setup({ files: withMaterials ? [{ upload: { upload_id: 'synthetic-upload' }, purpose: 'evidence' }] : [] });
    const pending = s.create();
    await s.create();
    assert.equal(s.calls.length, 1);
    assert.equal(s.calls[0][1].materials.length, withMaterials ? 1 : 0);
    s.request.resolve({ id: 'project_alpha', name: 'project_alpha' });
    await pending;
    await s.create();
    assert.equal(s.calls.length, 1);
    assert.equal(s.routes.length, 1);
    assert.deepEqual(s.busy, [true]);
  });
}

test('创建失败可修正重试', async () => {
  const s = setup();
  const pending = s.create();
  s.request.reject(Object.assign(new Error('name conflict'), { code: 'project_name_conflict' }));
  await pending;
  assert.deepEqual(s.busy, [true, false]);
  s.ctx.api.createProject = async () => { s.calls.push(['retry']); return { id: 'project_beta' }; };
  await s.create();
  assert.equal(s.calls.length, 2);
  assert.equal(s.routes.length, 1);
});

test('继承初始化失败不解锁已成功的建项，仍进入已创建项目', async () => {
  const s = setup({ inheritance: { option: 'synthetic-option', source: 'synthetic-source', mode: 'copy' } });
  const pending = s.create();
  s.request.resolve({ id: 'project_alpha', inheritance_init: { command: 'init' } });
  await Promise.resolve();
  await s.create();
  assert.equal(s.calls[0][0], 'inheritance');
  s.init.reject(new Error('initialization unavailable'));
  await pending;
  await s.create();
  assert.equal(s.calls.length, 1);
  assert.deepEqual(s.busy, [true]);
  assert.equal(s.routes.length, 1);
  assert.ok(s.notices.some((n) => n.includes('初始化核对未启动')));
});

test('离开向导后迟到的创建响应不跳转、不弹提示', async () => {
  const s = setup();
  const pending = s.create();
  s.ctx.mountedRef.current = false;
  s.request.resolve({ id: 'project_alpha' });
  await pending;
  assert.deepEqual(s.routes, []);
  assert.deepEqual(s.notices, []);
});
