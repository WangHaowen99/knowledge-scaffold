import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';
import { api } from '../src/lib/api.js';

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
    return { ok: true, status: 200, json: async () => ({ deleted: true }) };
  };

  await api.deleteFile('workspace_demo', 'ontology/scripts/区域 query.sql', 'rev-demo');

  assert.equal(call.options.method, 'DELETE');
  const url = new URL(call.path, 'http://localhost');
  assert.equal(url.pathname, '/api/projects/workspace_demo/file');
  assert.equal(url.searchParams.get('path'), 'ontology/scripts/区域 query.sql');
  assert.equal(url.searchParams.get('expected_revision'), 'rev-demo');
});

test('SQL paged preview sends its position and binds to the original revision', async () => {
  globalThis.localStorage = { getItem: () => null };
  let call;
  globalThis.fetch = async (path, options) => {
    call = { path, options };
    return { ok: true, status: 200, json: async () => ({ content: 'SELECT 1;' }) };
  };

  await api.readFileSegment('workspace_demo', 'ontology/scripts/区域 query.sql', {
    offset: 102400,
    startLine: 5432,
    revision: 'rev-demo',
  });

  const url = new URL(call.path, 'http://localhost');
  assert.equal(url.pathname, '/api/projects/workspace_demo/file-segment');
  assert.equal(url.searchParams.get('path'), 'ontology/scripts/区域 query.sql');
  assert.equal(url.searchParams.get('offset'), '102400');
  assert.equal(url.searchParams.get('start_line'), '5432');
  assert.equal(url.searchParams.get('expected_revision'), 'rev-demo');
});
