import assert from 'node:assert/strict';
import test from 'node:test';
import { createApi } from '../src/api/endpoints.js';
import { createClient, createTokenStore } from '../src/api/client.js';

for (const engine of ['claude', 'jiuwen']) {
  test(`${engine}: probe posts the draft and key removal uses a separate DELETE`, async () => {
    const calls = [];
    const api = createApi(createClient({
      tokens: createTokenStore(null),
      fetchImpl: async (url, options) => {
        calls.push({ path: new URL(url, 'http://localhost').pathname, ...options });
        return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
      },
    }));
    const draft = { base_url: 'https://gateway.example.com/v1', api_key: '', model: 'synthetic-model' };
    await api.testAdminModelSettings(engine, draft);
    await api.clearAdminModelKey(engine);
    assert.equal(calls[0].path, `/api/v1/admin/settings/model/${engine}/test`);
    assert.equal(calls[0].method, 'POST');
    assert.deepEqual(JSON.parse(calls[0].body), draft);
    assert.equal(calls[1].path, `/api/v1/admin/settings/model/${engine}/key`);
    assert.equal(calls[1].method, 'DELETE');
    assert.equal(calls.length, 2);
  });
}
