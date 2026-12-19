// Synthetic model settings only.
import assert from 'node:assert/strict';
import test from 'node:test';
import { errorText } from '../src/enterprise/management.js';
import { ApiError, apiFetch } from '../src/lib/api.js';
import {
  MASK, isModelDirty, modelDraft, modelErrorHint, modelPayload, needsReindexWarning, probeSummary, validateModelDraft,
} from '../src/enterprise/weknoraModels.js';

const entry = {
  configured: true, name: 'example', base_url: 'https://service.example.net/v1', provider: 'generic',
  api_key: MASK, model_id: 'example_a', dimension: 512,
};
const embedding = modelDraft('embedding', entry);
const chat = modelDraft('chat', entry);

test('model drafts preserve only editable fields and unchanged or explicitly cleared keys', () => {
  assert.equal(isModelDirty('chat', chat, entry), false);
  assert.equal(isModelDirty('embedding', embedding, entry), false);
  assert.equal('dimension' in chat, false);
  assert.deepEqual(modelPayload(chat, entry), { ...chat, model_id: 'example_a' });
  const changed = { ...embedding, api_key: '' };
  assert.equal(isModelDirty('embedding', changed, entry), true);
  assert.equal(needsReindexWarning(changed, entry), false);
  assert.deepEqual(modelPayload(changed, entry), { ...changed, model_id: 'example_a', dimension: 512 });
  assert.equal(modelPayload({ ...chat, api_key: ' ' }, entry).api_key, ' ');
  assert.ok(validateModelDraft(chat, { ...entry, configured: false }));
  assert.ok(validateModelDraft(chat, { ...entry, api_key: '' }));
  assert.equal(validateModelDraft({ ...chat, api_key: '' }, { ...entry, configured: false }), '');
});

test('only changes to embedding parameters require reindex confirmation', () => {
  assert.equal(needsReindexWarning({ ...chat, name: 'changed' }, entry), false);
  assert.equal(needsReindexWarning({ ...embedding, name: ' example ' }, entry), false);
  for (const field of ['name', 'base_url', 'provider', 'dimension']) {
    const changed = { ...embedding, [field]: field === 'dimension' ? '1024' : 'changed' };
    assert.ok(isModelDirty('embedding', changed, entry));
    assert.ok(needsReindexWarning(changed, entry));
  }
});

test('validation rejects invalid endpoints and accepts integer dimensions in range', () => {
  for (const base_url of ['', 'ftp://example.org', 'https://', 'https://example.org:0', 'https://example.org/#',
    'https://example.org/?q=1', 'https://example.org/a b', 'https://operator_a@example.org']) {
    assert.ok(validateModelDraft({ ...chat, base_url }, entry));
  }
  for (const field of ['name', 'provider']) assert.ok(validateModelDraft({ ...chat, [field]: ' ' }, entry));
  for (const dimension of ['1', '65536']) {
    assert.equal(validateModelDraft({ ...embedding, dimension, base_url: 'http://localhost' }, entry), '');
  }
  for (const dimension of ['', '0', '-1', '65537', '1.5', '1e3']) {
    assert.ok(validateModelDraft({ ...embedding, dimension }, entry));
  }
  assert.match(probeSummary({ ok: true, dimension: 512, elapsed_ms: 10 }), /10 ms.*512/);
  assert.match(probeSummary({ ok: false, elapsed_ms: 15, error: '服务不可用' }), /15 ms.*服务不可用/);
});

test('probe failures preserve the reason and omit unavailable metrics', () => {
  assert.equal(probeSummary({ ok: false, error: '  Chat 429。 ' }), '连通性验证失败：Chat 429。');
  assert.equal(probeSummary({ ok: false, elapsed_ms: 0, error: '\n' }), '连通性验证失败（耗时 0 ms）：请检查模型配置。');
  assert.equal(probeSummary({ ok: false }), '连通性验证失败：请检查模型配置。');
});

test('model feedback keeps complete 502 detail once and distinguishes uncertain saves from rejected validation', async (t) => {
  const upstream = 'HTTP 503 model_unavailable\n向量模型暂不可用，请稍后重试。';
  const detail = '保存失败：' + upstream;
  const error = { message: '保存失败', code: 'upstream_failed', kind: 'embedding', upstream_error: upstream };
  t.mock.method(globalThis, 'fetch', async () => Response.json({ detail, error }, { status: 502 }));
  await assert.rejects(apiFetch('/api/enterprise/weknora-settings/put'), (ex) => {
    assert.ok(ex instanceof ApiError);
    assert.equal(ex.status, 502);
    assert.equal(errorText(ex), detail);
    assert.equal(modelErrorHint(ex, true), '原配置可能未更新，请刷新页面核对配置状态。');
    assert.equal(modelErrorHint(ex, false), '');
    return true;
  });
});

test('model validation uses error.message when detail is absent and preserves the error code', async (t) => {
  const error = { code: 'model_test_failed', message: 'HTTP 429 请求过于频繁' };
  t.mock.method(globalThis, 'fetch', async () => Response.json({ error }, { status: 422 }));
  await assert.rejects(apiFetch('/api/enterprise/weknora-settings/test'), (ex) => {
    assert.equal(errorText(ex), error.message);
    assert.equal(modelErrorHint(ex, true), '连通性验证未通过，原配置未更改。');
    return true;
  });
  assert.equal(errorText(new Error()), '连接失败，请刷新后核对结果。');
});

test('only model settings complete short or missing upstream text without repeating the shared prefix', async (t) => {
  const upstream = 'HTTP 503 model_unavailable\n向量模型暂不可用';
  const error = { code: 'backend_error', message: '模型服务异常', upstream_error: upstream };
  let detail = error.message + '：HTTP 503 model_un';
  t.mock.method(globalThis, 'fetch', async () => Response.json({ detail, error }, { status: 502 }));
  const get = () => apiFetch('/api/enterprise/weknora-settings/get');
  await assert.rejects(get(), (ex) => errorText(ex) === error.message + '：' + upstream);
  detail = error.message;
  await assert.rejects(get(), (ex) => errorText(ex) === detail + '\n' + upstream);
  await assert.rejects(apiFetch('/api/enterprise/overview'), (ex) => errorText(ex) === detail);
});
