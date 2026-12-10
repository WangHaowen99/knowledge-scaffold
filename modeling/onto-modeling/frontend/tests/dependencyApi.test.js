import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';
import test from 'node:test';
import { createApi } from '../src/api/endpoints.js';
import { createClient, createTokenStore } from '../src/api/client.js';
import { handle } from '../src/app/packBridge.js';

test('upstream material reads carry entry identity and explicit pagination', async () => {
  const calls = [];
  const api = createApi({ get: async (path, options) => { calls.push({ path, options }); return {}; } });
  await api.upstreamMaterials('project_alpha', 'ontology/rule/rule_a.md');
  const query = { entry: 'ontology/rule/rule_a.md', path: 'resource/others/source_demo.md',
    dependency: 'public', anchor: 'L2', offset: 20, text_offset: 1000 };
  await api.upstreamMaterialRead('project_alpha', query);
  assert.deepEqual(calls, [
    { path: '/projects/project_alpha/deps/materials', options: { query: { entry: query.entry } } },
    { path: '/projects/project_alpha/deps/materials/read', options: { query } },
  ]);
});

test('dependency source and release reads forward abort signals', async () => {
  const calls = [];
  const api = createApi({ get: async (path, options) => { calls.push({ path, options }); return { items: [] }; } });
  const controller = new AbortController();
  await api.dependencySources({ signal: controller.signal });
  await api.dependencySourceVersions('project_alpha', { signal: controller.signal });
  assert.deepEqual(calls, [
    { path: '/dependency-projects/sources', options: { signal: controller.signal } },
    { path: '/dependency-projects/sources/project_alpha/versions', options: { signal: controller.signal } },
  ]);
});

test('aborting a stale dependency release request cancels its fetch', async () => {
  const fetchImpl = (_url, { signal }) => new Promise((_resolve, reject) => {
    const abort = () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' }));
    if (signal.aborted) abort();
    else signal.addEventListener('abort', abort, { once: true });
  });
  const api = createApi(createClient({ fetchImpl, tokens: createTokenStore(null) }));
  const controller = new AbortController();
  const pending = api.dependencySourceVersions('project_alpha', { signal: controller.signal });
  controller.abort();
  await assert.rejects(pending, { name: 'AbortError' });
});

test('dependency creation retries with one intent and ordinary creation keeps its body', async () => {
  globalThis.crypto ??= webcrypto;
  const saved = new Map();
  const previous = globalThis.localStorage;
  globalThis.localStorage = { getItem: (k) => saved.get(k), setItem: (k, v) => saved.set(k, v), removeItem: (k) => saved.delete(k) };
  const calls = [];
  let failed = true;
  const api = createApi({ post: async (path, body) => {
    calls.push({ path, body });
    if (path === '/dependency-projects' && failed) { failed = false; throw new Error('synthetic network interruption'); }
    return { id: 'project_alpha' };
  } });
  try {
    await assert.rejects(api.createDependencyProject({ name: 'project_alpha', source: { release_id: 'release_a' } }));
    await api.createDependencyProject({ name: 'project_alpha', source: { release_id: 'release_a' } });
    assert.equal(calls[0].body.request_id, calls[1].body.request_id);
    const plain = { name: 'workspace_demo', goal: 'synthetic goal' };
    await api.createProject(plain);
    assert.deepEqual(calls[2], { path: '/projects', body: plain });
  } finally { globalThis.localStorage = previous; }
});

test('bridge only exposes dependency mutations to declared protection plugins', async () => {
  const context = { pack: 'synthetic-builder', page: { id: 'scenario' }, state: {} };
  const call = { method: 'settings.set', params: { values: { mode: 'customizable' } } };
  await assert.rejects(handle(call, context, {}), (error) => error.code === 'forbidden');
  const response = await handle(call, { ...context, dependencyProtection: true },
    { dependencyCall: async (method, params) => ({ method, params }) });
  assert.equal(response.method, 'settings.set');
  assert.equal(response.params.values.mode, 'customizable');
  const graph = await handle({ method: 'graph.query', params: {} }, context,
    { dependencyCall: async () => ({ edges: [] }) });
  assert.deepEqual(graph, { edges: [] });
});

test('plugin navigation stays inside approved project pages', async () => {
  const context = { page: { id: 'scenario' } }, calls = [];
  const deps = { openProjectPage: async (...args) => calls.push(args) };
  await handle({ method: 'project.open', params: { page: 'studio', project_id: 'project_alpha' } }, context, deps);
  await handle({ method: 'project.open', params: { page: 'synthetic-builder:scenario' } }, context, deps);
  await assert.rejects(handle({ method: 'project.open', params: { page: 'https://example.com' } }, context, deps));
  await assert.rejects(handle({ method: 'project.open', params: { page: 'ops-users' } }, context, deps));
  assert.deepEqual(calls, [['studio', 'project_alpha'], ['synthetic-builder:scenario', undefined]]);
});
