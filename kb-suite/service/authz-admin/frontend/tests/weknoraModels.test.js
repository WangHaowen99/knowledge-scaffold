// Synthetic model settings only.
import assert from 'node:assert/strict';
import test from 'node:test';
import {
  MASK, isModelDirty, modelDraft, modelPayload, needsReindexWarning, probeSummary, validateModelDraft,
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
