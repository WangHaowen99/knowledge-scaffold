import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';
import { api } from '../src/api/files.js';
import { createApi } from '../src/api/endpoints.js';
import { createClient, createTokenStore } from '../src/api/client.js';

const originalFetch = globalThis.fetch;
const originalLocalStorage = globalThis.localStorage;

afterEach(() => {
  globalThis.fetch = originalFetch;
  globalThis.localStorage = originalLocalStorage;
});

test('SQL resource deletion sends the revision used for confirmation', async () => {
  globalThis.localStorage = { getItem: () => null };
  let call;
  globalThis.fetch = async (path, options) => {
    call = { path, options };
    return { ok: true, status: 200, text: async () => JSON.stringify({ deleted: true }) };
  };

  await api.deleteFile('workspace_demo', 'ontology/scripts/区域 query.sql', 'rev-demo');

  assert.equal(call.options.method, 'DELETE');
  const url = new URL(call.path, 'http://localhost');
  assert.equal(url.pathname, '/api/v1/projects/workspace_demo/files/content');
  assert.equal(url.searchParams.get('path'), 'ontology/scripts/区域 query.sql');
  assert.equal(url.searchParams.get('expected_revision'), 'rev-demo');
});

test('SQL paged preview sends its position and binds to the original revision', async () => {
  globalThis.localStorage = { getItem: () => null };
  let call;
  globalThis.fetch = async (path, options) => {
    call = { path, options };
    return { ok: true, status: 200, text: async () => JSON.stringify({ content: 'SELECT 1;' }) };
  };

  await api.readFileSegment('workspace_demo', 'ontology/scripts/区域 query.sql', {
    offset: 102400,
    startLine: 5432,
    revision: 'rev-demo',
  });

  const url = new URL(call.path, 'http://localhost');
  assert.equal(url.pathname, '/api/v1/projects/workspace_demo/files/segment');
  assert.equal(url.searchParams.get('path'), 'ontology/scripts/区域 query.sql');
  assert.equal(url.searchParams.get('offset'), '102400');
  assert.equal(url.searchParams.get('start_line'), '5432');
  assert.equal(url.searchParams.get('expected_revision'), 'rev-demo');
});

test('application SQL endpoints use the shared v1 client with encoded paths and revisions', async () => {
  const calls = [];
  const client = createClient({
    tokens: createTokenStore(null),
    fetchImpl: async (url, options) => {
      calls.push({ url: new URL(url, 'http://localhost'), options });
      return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
    },
  });
  const appApi = createApi(client);
  const path = 'ontology/scripts/区域 + query.sql';
  await appApi.fileSegment('workspace_demo', path, { offset: 102400, revision: 'rev+demo=' });
  await appApi.deleteFile('workspace_demo', path, 'rev+demo=');
  assert.equal(calls[0].url.pathname, '/api/v1/projects/workspace_demo/files/segment');
  assert.equal(calls[0].url.searchParams.get('offset'), '102400');
  assert.equal(calls[1].options.method, 'DELETE');
  for (const call of calls) {
    assert.equal(call.url.searchParams.get('path'), path);
    assert.equal(call.url.searchParams.get('expected_revision'), 'rev+demo=');
  }
});
