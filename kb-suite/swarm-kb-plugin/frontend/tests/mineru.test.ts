import assert from 'node:assert/strict';
import { test } from 'node:test';
import { initialSetting, statusLine } from '../src/mineru.ts';

const backend = (extra: object) => ({ id: 'kbs', label: 'kb-service', healthy: true, supported: true, ...extra });

test('the form starts from the saved setting, else from a backend that runs MinerU from its deployment', () => {
  const saved = { enabled: true, api_url: 'http://mineru.example.com', mode: 'hybrid' as const };
  assert.deepEqual(initialSetting({ saved, backends: [] }), saved);
  const current = (enabled: boolean, api_url: string) => ({ enabled, api_url, mode: 'pipeline' as const, source: 'deployment' as const, status: { available: enabled } });
  assert.deepEqual(
    initialSetting({ saved: null, backends: [backend({ current: current(false, '') }), backend({ id: 'dap', current: current(true, 'http://host.docker.internal:18732') })] }),
    { enabled: true, api_url: 'http://host.docker.internal:18732', mode: 'pipeline' },
  );
  assert.deepEqual(initialSetting({ saved: null, backends: [] }), { enabled: false, api_url: '', mode: 'pipeline' });
});

test('a status line names the MinerU version or the reason it is not reachable', () => {
  assert.deepEqual(statusLine(backend({}), { available: true, version: '3.4.5' }), { ok: true, text: '已连接（MinerU 3.4.5）' });
  assert.deepEqual(statusLine(backend({}), { available: false, message: 'WeKnora 的安全策略不允许访问' }), {
    ok: false,
    text: 'WeKnora 的安全策略不允许访问',
  });
  assert.deepEqual(statusLine(backend({ error: '这个后端不使用 MinerU 设置' }), undefined), { ok: false, text: '这个后端不使用 MinerU 设置' });
});

test('a mode check becomes a verdict, and an unusable mode cannot be saved', async () => {
  const { modeVerdict, saveBlock, checkKey } = await import('../src/mineru.ts');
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
  assert.equal(checkKey('http://mineru.example.com:8000/ ', 'vlm'), 'http://mineru.example.com:8000|vlm');
});
