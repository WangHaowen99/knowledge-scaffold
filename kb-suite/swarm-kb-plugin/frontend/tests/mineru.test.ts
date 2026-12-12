import assert from 'node:assert/strict';
import { test } from 'node:test';
import { DEFAULT_URL, backendRow, cardVerdict, connectivityToast, deploymentUrl, initialSetting, modeVerdict, normalUrl, saveBlock, statusLine, unreachableModes, when } from '../src/mineru.ts';

const backend = (extra: object) => ({ id: 'kbs', label: 'kb-service', healthy: true, supported: true, ...extra });

test('the form starts from the saved setting; before anything is saved MinerU is off with default url', () => {
  const saved = { enabled: true, api_url: 'https://mineru.example.com', mode: 'hybrid' as const };
  assert.deepEqual(initialSetting({ saved, checks: {}, backends: [] }), saved);
  assert.deepEqual(initialSetting({ saved: null, checks: {}, backends: [] }), { enabled: false, api_url: DEFAULT_URL, mode: 'pipeline' });
});

test('when MinerU is unreachable from all supported backends, all three modes are marked unavailable', () => {
  const down = [
    backend({ status: { available: false, message: '连不上 MinerU：ConnectError' } }),
    backend({ id: 'wk', label: 'WeKnora', supported: false, error: '不使用' }),
  ];
  const modes = unreachableModes(down, 1700000000);
  assert.ok(modes);
  for (const key of ['pipeline', 'hybrid', 'vlm'] as const) {
    assert.deepEqual(modes[key], {
      mode: key,
      supported: false,
      slow: false,
      seconds: null,
      message: '连不上 MinerU：ConnectError',
      checked_at: 1700000000,
    });
  }
  assert.equal(unreachableModes([backend({ status: { available: true, version: '3.4.5' } })], 1700000000), null);
});

test('before anything is saved the address a backend runs with is offered', () => {
  const current = (api_url: string) => ({ enabled: true, api_url, mode: 'pipeline' as const, source: 'deployment' as const, status: { available: true } });
  assert.equal(deploymentUrl([backend({ current: current('') }), backend({ id: 'dap', current: current('https://mineru.example.com:8000') })]), 'https://mineru.example.com:8000');
  assert.equal(deploymentUrl([backend({})]), '');
});

test('a status line names the MinerU version or the reason it is not reachable', () => {
  assert.deepEqual(statusLine(backend({}), { available: true, version: '3.4.5' }), { ok: true, text: '已连接（MinerU 3.4.5）' });
  assert.deepEqual(statusLine(backend({}), { available: false, message: 'WeKnora 的安全策略不允许访问' }), {
    ok: false,
    text: 'WeKnora 的安全策略不允许访问',
  });
  assert.deepEqual(statusLine(backend({ error: '这个后端不使用 MinerU 设置' }), undefined), { ok: false, text: '这个后端不使用 MinerU 设置' });
});

test('a mode check becomes a verdict, and an unusable mode cannot be saved', () => {
  assert.equal(modeVerdict(undefined), null);
  assert.equal(modeVerdict('running')?.tone, 'pending');
  const ok = { mode: 'pipeline' as const, supported: true, slow: false, seconds: 6, message: null };
  assert.deepEqual(modeVerdict(ok), { tone: 'ok', badge: '可用', text: '这台 MinerU 支持这个模式，试解析 1 页用了 6 秒' });
  const slow = { mode: 'hybrid' as const, supported: null, slow: true, seconds: 90, message: '90 秒内没有解析完 1 页' };
  assert.equal(modeVerdict(slow)?.tone, 'warn');
  const bad = { mode: 'vlm' as const, supported: false, slow: false, seconds: 3, message: '没有视觉大模型权重' };
  assert.deepEqual(modeVerdict(bad), { tone: 'bad', badge: '不可用', text: '没有视觉大模型权重' });
  assert.equal(saveBlock(true, bad), '这台 MinerU 不支持所选的解析模式');
  assert.equal(saveBlock(true, 'running'), '正在校验解析模式');
  assert.equal(saveBlock(true, slow), null);
  assert.equal(saveBlock(false, bad), null);
});

test('addresses are keyed without spaces or a trailing slash; recorded times read as month-day hour:minute', () => {
  assert.equal(normalUrl(' https://mineru.example.com:8000/ '), 'https://mineru.example.com:8000');
  assert.match(when(1795900000), /^\d{2}-\d{2} \d{2}:\d{2}$/);
  assert.equal(when(undefined), '');
});

test('a mode card says the verdict and the time per page in a few words', () => {
  assert.equal(cardVerdict(undefined), null);
  assert.deepEqual(cardVerdict('running'), { tone: 'pending', text: '校验中…' });
  assert.deepEqual(cardVerdict({ mode: 'pipeline', supported: true, slow: false, seconds: 3.2, message: null }), { tone: 'ok', text: '可用 · 3.2 秒/页' });
  assert.deepEqual(cardVerdict({ mode: 'vlm', supported: false, slow: false, seconds: null, message: '没有权重' }), { tone: 'bad', text: '不可用' });
});

test('a backend row shows the test of the address once there is one, else what the backend uses now', () => {
  const entry = backend({ current: { enabled: true, api_url: 'http://mineru.example.com:8000', mode: 'pipeline', source: 'settings', status: { available: true, version: '3.4.5' } } });
  assert.deepEqual(backendRow(entry, undefined, 'http://mineru.example.com:8000'), {
    ok: true,
    tone: 'ok',
    text: '已连通 · MinerU 3.4.5',
    detail: '现在使用页面设置',
  });
  const failed = backend({ status: { available: false, message: '连不上' } });
  assert.deepEqual(backendRow(entry, failed, 'http://other.example.com:8000'), {
    ok: false,
    tone: 'bad',
    text: '连不上',
    detail: '测试结果：http://mineru.example.com:8000',
  });
  const off = backend({ current: { enabled: false, api_url: '', mode: 'pipeline', source: 'settings', status: { available: false, message: '未开启' } } });
  assert.deepEqual(backendRow(off, undefined, ''), { ok: false, tone: 'off', text: '未开启', detail: '现在使用页面设置' });
  const checking = backend({});
  assert.deepEqual(backendRow(checking, undefined, '', true), { ok: false, tone: 'off', text: '检测连通性中…', detail: '' });
  const unsupported = backend({ supported: false });
  assert.deepEqual(backendRow(unsupported, undefined, '', true), { ok: false, tone: 'off', text: '不使用 MinerU 设置', detail: '' });
});

test('the connection test toast names the MinerU version, or the backend that cannot reach it and why', () => {
  const reach = { available: true, version: '3.4.5' };
  assert.deepEqual(connectivityToast([backend({ status: reach }), backend({ id: 'wk', label: 'WeKnora', supported: false, error: '不使用' })]), {
    ok: true,
    text: '连接成功：kb-service（MinerU 3.4.5）',
  });
  assert.deepEqual(connectivityToast([backend({ status: { available: false, message: '连不上 MinerU：ConnectError' } })]), {
    ok: false,
    text: '连接失败：kb-service，连不上 MinerU：ConnectError',
  });
  assert.equal(connectivityToast([]).text, '没有知识后端使用 MinerU 设置');
});
