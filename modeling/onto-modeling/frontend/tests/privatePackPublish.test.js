// Synthetic private-name conflict rendered through the production publication card.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { runInNewContext } from 'node:vm';
import test from 'node:test';
import { build } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { installBlock, isPublishable, publishBody } from '../src/pages/plugins/uploadModel.js';
import { createApi } from '../src/api/endpoints.js';

const compiled = await build({
  stdin: {
    contents: `export { PublishCard } from './src/pages/plugins/uploadParts.jsx';
      export { default as PrivatePackCleanup } from './src/pages/plugins/PrivatePackCleanup.jsx';
      export { AppCtx } from './src/app/context.js';`,
    resolveDir: fileURLToPath(new URL('..', import.meta.url)),
  },
  bundle: true, write: false, platform: 'node', format: 'cjs', jsx: 'automatic', packages: 'external',
});
const module = { exports: {} };
runInNewContext(compiled.outputFiles[0].text, {
  module, exports: module.exports, require: createRequire(import.meta.url),
});
const { PublishCard, PrivatePackCleanup, AppCtx } = module.exports;
const upload = { id: 'synthetic-upload', name: 'synthetic-pack', state: 'passed', summary: { fail: 0 } };

test('private-name takeover requires a separate confirmation before publish', () => {
  const html = renderToStaticMarkup(createElement(PublishCard, {
    upload: { ...upload, private_conflict: { revision: 'synthetic-revision' } },
    rollout: { total: 0, projects: [] }, busy: false,
  }));
  assert.match(html, /我确认接管此名称/);
  assert.match(html, /<button[^>]*disabled=""[^>]*>.*?发布到 beta/);
});

test('ordinary publication sends no takeover; confirmed publication binds the revision', () => {
  const form = { channel: 'stable', by: 'project', percent: 100 };
  assert.equal(publishBody(form).takeover_revision, undefined);
  assert.equal(publishBody({ ...form, takeoverRevision: 'revision-a' }).takeover_revision, 'revision-a');
  assert.equal(isPublishable({ ...upload, state: 'removed' }), false);
  assert.match(installBlock({ state: 'removed' }), /已失效/);
});

test('same-version name failure offers controlled takeover but other failures block it', () => {
  const candidate = {
    ...upload, state: 'failed', summary: { fail: 1 },
    checks: [{ id: 'names', result: 'fail' }], private_conflict: { revision: 'synthetic-revision' },
  };
  assert.equal(isPublishable(candidate), true);
  const html = renderToStaticMarkup(createElement(PublishCard, {
    upload: candidate, rollout: { total: 0, projects: [] }, busy: false,
  }));
  assert.match(html, /我确认接管此名称/);
  assert.match(html, /<button[^>]*disabled=""[^>]*>.*?发布到 beta/);
  assert.equal(isPublishable({ ...candidate, private_conflict: null }), false);
  assert.equal(isPublishable({ ...candidate, scope: 'private' }), false);
  assert.equal(isPublishable({
    ...candidate, checks: [...candidate.checks, { id: 'checksums', result: 'fail' }],
  }), false);
});

test('administrator and owner have independent cleanup endpoints bound to a revision', async () => {
  const calls = [];
  const api = createApi({
    get: async (path) => { calls.push({ path }); return { items: [] }; },
    post: async (path, body) => { calls.push({ path, body }); return { state: 'removed' }; },
  });
  await api.adminPrivatePacks();
  await api.removeAdminPrivatePack('synthetic-pack', 'revision-a');
  await api.myPrivatePacks();
  await api.removeMyPrivatePack('synthetic-pack', 'revision-b');
  assert.deepEqual(calls, [
    { path: '/admin/packs/private-packs' },
    { path: '/admin/packs/private-packs/synthetic-pack/remove', body: { revision: 'revision-a' } },
    { path: '/me/private-packs' },
    { path: '/me/private-packs/synthetic-pack/remove', body: { revision: 'revision-b' } },
  ]);
});

test('cleanup card exposes administrator mode and explains historical reference protection', () => {
  for (const administrator of [false, true]) {
    const html = renderToStaticMarkup(createElement(AppCtx.Provider, { value: { api: {} } },
      createElement(PrivatePackCleanup, { administrator, tick: 0, onChanged() {} })));
    assert.match(html, administrator ? /管理用户私有包/ : /已安装的私有包/);
    assert.match(html, /已使用过的项目历史也算引用/);
    assert.doesNotMatch(html, /确认清理/);
  }
});
