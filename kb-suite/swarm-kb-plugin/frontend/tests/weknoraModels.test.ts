import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  buildModelPayload, draftFromEntry, formatTestSummary, isModelDirty, needsReindexWarning, validateModelDraft,
  type WeKnoraModelEntry, type WeKnoraModelKind, type WeKnoraModelTestResult,
} from '../src/weknoraModels.ts';

// All fixtures are synthetic; API keys are masks or explicit placeholders.
const entry: WeKnoraModelEntry = {
  model_id: 'model_demo', name: 'model-demo', base_url: 'https://models.example.com/v1',
  provider: 'custom-protocol', api_key: '******', configured: true, dimension: 2048,
};
const empty: WeKnoraModelEntry = { model_id: '', name: '', base_url: '', provider: 'generic', api_key: '', configured: false };
const result: WeKnoraModelTestResult = { ok: true, kind: 'embedding', elapsed_ms: 420, error: null, dimension: 2048, observations: {} };

test('drafts retain custom protocols, masks, kind and configuration status; missing dimensions default to 1024', () => {
  const draft = draftFromEntry('embedding', entry);
  assert.deepEqual(draft, {
    kind: 'embedding', configured: true, name: 'model-demo', base_url: 'https://models.example.com/v1',
    provider: 'custom-protocol', api_key: '******', dimension: '2048',
  });
  assert.equal(draftFromEntry('embedding', empty).dimension, '1024');
  assert.equal(draftFromEntry('embedding', { ...empty, dimension: 0 }).dimension, '1024');
  assert.equal(draftFromEntry('chat', empty).api_key, '');
  assert.equal(draftFromEntry('chat', empty).configured, false);
});

test('dirty detection covers each editable field and ignores dimension for chat', () => {
  for (const kind of ['chat', 'embedding'] as const) {
    const draft = draftFromEntry(kind, entry);
    assert.equal(isModelDirty(kind, draft, entry), false);
    for (const field of ['name', 'base_url', 'provider', 'api_key'] as const) {
      assert.equal(isModelDirty(kind, { ...draft, [field]: '' }, entry), true, `${kind}: ${field}`);
    }
    assert.equal(isModelDirty(kind, { ...draft, dimension: '1024' }, entry), kind === 'embedding');
    assert.equal(isModelDirty(kind, draft, { ...entry, model_id: 'model_other', configured: false }), false);
  }
});

test('validation requires a name, HTTP address and provider, but accepts custom protocols and empty keys', () => {
  const draft = draftFromEntry('chat', entry);
  assert.equal(validateModelDraft('chat', draft), null);
  assert.match(validateModelDraft('chat', { ...draft, name: '  ' })!, /模型名称/);
  assert.match(validateModelDraft('chat', { ...draft, base_url: '  ' })!, /接口地址/);
  for (const base_url of ['models.example.com', 'ftp://models.example.com', 'javascript:void(0)']) {
    assert.match(validateModelDraft('chat', { ...draft, base_url })!, /http/);
  }
  assert.match(validateModelDraft('chat', { ...draft, provider: '\t' })!, /供应商/);
  assert.equal(validateModelDraft('chat', { ...draft, base_url: ' http://models.example.com/v1 ', api_key: '' }), null);
  assert.equal(validateModelDraft('chat', { ...draft, dimension: 'invalid' }), null);
});

test('embedding dimensions must be decimal integers in the supported range', () => {
  const draft = draftFromEntry('embedding', entry);
  for (const dimension of ['', ' ', '0', '-1', '65537', '1.5', 'NaN', 'Infinity', '1e3', '0x400']) {
    assert.match(validateModelDraft('embedding', { ...draft, dimension })!, /1\.\.65536/, dimension);
  }
  for (const dimension of ['1', '1024', '65536', ' 2048 ']) {
    assert.equal(validateModelDraft('embedding', { ...draft, dimension }), null, dimension);
  }
});

test('an unconfigured model cannot reuse a masked key, but may use a new key or an unauthenticated service', () => {
  for (const kind of ['chat', 'embedding'] as const) {
    const draft = draftFromEntry(kind, { ...entry, configured: false, model_id: '' });
    assert.match(validateModelDraft(kind, draft)!, /填写新的 API Key/);
    assert.equal(validateModelDraft(kind, { ...draft, api_key: '' }), null);
    assert.equal(validateModelDraft(kind, { ...draft, api_key: 'your-api-key-here' }), null);
    assert.equal(validateModelDraft(kind, { ...draft, configured: true }), null);
  }
});

test('payloads trim metadata, retain the initial id and preserve masked, cleared and replacement keys exactly', () => {
  for (const kind of ['chat', 'embedding'] as const) {
    for (const api_key of ['******', '', ' your-api-key-here ']) {
      const draft = { ...draftFromEntry(kind, entry), name: ' model-demo ', provider: ' custom-protocol ', base_url: ' https://models.example.com/v1 ', api_key };
      assert.deepEqual(buildModelPayload(kind, draft, entry), {
        model_id: 'model_demo', name: 'model-demo', provider: 'custom-protocol', base_url: 'https://models.example.com/v1', api_key,
        ...(kind === 'embedding' ? { dimension: 2048 } : {}),
      });
      assert.equal('model_id' in buildModelPayload(kind, draft, empty), false);
    }
  }
});

test('only embedding identity or dimension changes need a reindex warning, including first configuration', () => {
  for (const kind of ['chat', 'embedding'] as const) {
    const draft = draftFromEntry(kind, entry);
    assert.equal(needsReindexWarning(draft, entry), false);
    for (const change of [{ name: 'model-other' }, { base_url: 'https://example.com/v1' }, { provider: 'generic' }, { dimension: '1024' }]) {
      assert.equal(needsReindexWarning({ ...draft, ...change }, entry), kind === 'embedding');
    }
    for (const api_key of ['', 'your-api-key-here']) assert.equal(needsReindexWarning({ ...draft, api_key }, entry), false);
    assert.equal(needsReindexWarning({ ...draft, name: ` ${entry.name} `, dimension: '02048' }, entry), false);
  }
  assert.equal(needsReindexWarning(draftFromEntry('embedding', entry), empty), true);
});

test('test summaries include elapsed time and measured embedding dimension, without inventing a missing measurement', () => {
  assert.equal(formatTestSummary('embedding', result), '连通性验证通过（耗时 420 ms，实测维度 2048）');
  assert.equal(formatTestSummary('chat', { ...result, kind: 'chat', elapsed_ms: 0 }), '连通性验证通过（耗时 0 ms）');
  assert.equal(formatTestSummary('embedding', { ...result, dimension: null }), '连通性验证通过（耗时 420 ms）');
});

test('failure summaries preserve upstream errors, including line breaks, and handle missing details', () => {
  for (const kind of ['chat', 'embedding'] as WeKnoraModelKind[]) {
    for (const error of ['401 Unauthorized', '404 model_not_found', '429 rate limit', 'connection reset by peer', 'upstream error\n401 Unauthorized\nmodel-demo']) {
      assert.equal(formatTestSummary(kind, { ...result, ok: false, error }), `连通性验证失败：${error}`);
    }
    assert.equal(formatTestSummary(kind, { ...result, ok: false, error: null }), '连通性验证失败：上游未返回具体错误');
  }
});
