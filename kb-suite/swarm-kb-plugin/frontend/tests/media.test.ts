import assert from 'node:assert/strict';
import { test } from 'node:test';
import { EMPTY_MEDIA, addressNote, defaultMedia, initialMedia, mediaBackendRow, mediaSaveBlock, mediaStatusLine, testToast } from '../src/media.ts';

const backend = (extra: object) => ({ id: 'dap', label: 'DA 知识管线（平台）', healthy: true, supported: true, ...extra });
const current = (extra: object) => ({ enabled: true, api_url: '', model: 'whisper-1', api_key: '', source: 'settings' as const, status: { available: true }, ...extra });

test('the form starts from the saved setting; before anything is saved it defaults to the local service port and model', () => {
  const saved = { enabled: true, api_url: 'https://asr.example.com', model: 'whisper-1', api_key: '******' };
  assert.deepEqual(initialMedia({ kind: 'asr', saved, backends: [] }), saved);
  assert.deepEqual(initialMedia({ kind: 'asr', saved: null, backends: [] }), {
    enabled: false,
    api_url: 'http://host.docker.internal:18002/v1',
    model: 'whisper-large-v3-turbo',
    api_key: '',
  });
  assert.deepEqual(initialMedia({ kind: 'video', saved: null, backends: [] }), defaultMedia('video'));
  assert.deepEqual(defaultMedia('video'), {
    enabled: false,
    api_url: 'http://host.docker.internal:18003/v1',
    model: 'qwen3-vl-4b-instruct',
    api_key: '',
  });
});

test('an enabled service needs a model; an empty address falls back on the main model service', () => {
  assert.equal(mediaSaveBlock({ ...EMPTY_MEDIA, enabled: true }), '开启后要填写模型名');
  assert.equal(mediaSaveBlock({ ...EMPTY_MEDIA, enabled: true, model: 'qwen-vl-plus' }), null);
  assert.equal(mediaSaveBlock(EMPTY_MEDIA), null);
  assert.match(addressNote(' '), /主模型服务/);
  assert.equal(addressNote('https://asr.example.com'), '');
});

test('a status line says reachable without extra suffix, or why it failed', () => {
  assert.deepEqual(mediaStatusLine(backend({}), { available: true }), { tone: 'ok', text: '已连通' });
  assert.deepEqual(mediaStatusLine(backend({}), { available: true, message: '已用模型 qwen3-vl-4b-instruct 实际调用对话接口 /chat/completions' }), {
    tone: 'ok',
    text: '已连通',
  });
  assert.deepEqual(mediaStatusLine(backend({}), { available: false, message: '服务拒绝了密钥（HTTP 401）' }), { tone: 'bad', text: '服务拒绝了密钥（HTTP 401）' });
  assert.deepEqual(mediaStatusLine(backend({ error: '这个后端不使用语音转写和视频理解设置' }), undefined).tone, 'bad');
});

test('a backend row shows the test result first, then the service in use, and an off or pending service in grey', () => {
  const off = mediaBackendRow(backend({ current: current({ enabled: false, status: { available: false, message: '未开启' } }) }), undefined);
  assert.deepEqual(off, { tone: 'off', text: '未开启', detail: '现在使用页面设置' });
  const checking = mediaBackendRow(backend({}), undefined, true);
  assert.deepEqual(checking, { tone: 'off', text: '检测连通性中…', detail: '' });
  const unsupported = mediaBackendRow(backend({ supported: false }), undefined, true);
  assert.deepEqual(unsupported, { tone: 'off', text: '不使用这项设置', detail: '' });
  const using = mediaBackendRow(backend({ current: current({ source: 'deployment' }) }), undefined);
  assert.deepEqual(using, { tone: 'ok', text: '已连通', detail: '现在使用部署配置：模型 whisper-1' });
  const tested = mediaBackendRow(backend({ current: current({}) }), backend({ status: { available: false, message: '连不上：ConnectError' } }));
  assert.deepEqual(tested, { tone: 'bad', text: '连不上：ConnectError', detail: '测试结果' });
});

test('the test toast keeps success concise and names which backend failed and why', () => {
  const ok = { available: true, message: '已用模型 whisper-1 实际调用转写接口 /audio/transcriptions' };
  assert.deepEqual(testToast({ backends: [backend({ status: ok }), backend({ id: 'wk', label: 'WeKnora', supported: false, error: '不使用' })] }), {
    ok: true,
    text: '测试通过：DA 知识管线（平台）',
  });
  const missing = { available: false, message: '这个服务没有 Whisper 兼容的转写接口 /audio/transcriptions（HTTP 404）' };
  const failed = testToast({ backends: [backend({ status: missing })] });
  assert.equal(failed.ok, false);
  assert.match(failed.text, /^测试未通过：DA 知识管线（平台），这个服务没有/);
  assert.deepEqual(testToast({ backends: [backend({ healthy: false, error: '当前不可用：timeout' })] }), {
    ok: false,
    text: '测试未通过：DA 知识管线（平台），当前不可用：timeout',
  });
  assert.equal(testToast({ backends: [] }).text, '没有知识后端使用这项设置');
});
