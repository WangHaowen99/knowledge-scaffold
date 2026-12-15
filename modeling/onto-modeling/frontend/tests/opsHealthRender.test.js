// Synthetic O-13 dependency states rendered through the actual health component.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { runInNewContext } from 'node:vm';
import test from 'node:test';
import { build } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const compiled = await build({
  stdin: {
    contents: "export { HealthSection } from './src/pages/ops/ctlHealth.jsx';",
    resolveDir: fileURLToPath(new URL('..', import.meta.url)),
  },
  bundle: true, write: false, platform: 'node', format: 'cjs', jsx: 'automatic', packages: 'external',
});
const module = { exports: {} };
runInNewContext(compiled.outputFiles[0].text, { module, exports: module.exports, require: createRequire(import.meta.url) });
const { HealthSection } = module.exports;
const render = (dependencies) => renderToStaticMarkup(createElement(HealthSection, {
  health: { dependencies }, perm: { opsWrite: true }, onProbe() {},
}));

for (const status of ['ready', 'ok', 'slow']) {
  test(`healthy Auth capability (${status}) does not show a role warning`, () => {
    assert.doesNotMatch(render([{ name: 'auth_ops', status }]), /role="alert"/);
  });
}

for (const status of ['warn', 'fail', 'unknown']) {
  test(`abnormal Auth capability (${status}) keeps the actionable warning`, () => {
    const html = render([{ name: 'auth_ops', status, last_issue: '请升级 Auth 并配置运维账号' }]);
    assert.match(html, /role="alert"[^>]*>请升级 Auth 并配置运维账号/);
  });
}

test('missing capability detail gets a fallback warning; other dependencies do not', () => {
  assert.match(render([{ name: 'auth_ops' }]), /role="alert"[^>]*>运维角色能力尚未确认/);
  assert.doesNotMatch(render([{ name: 'auth_server', status: 'fail' }]), /role="alert"/);
  assert.doesNotMatch(render([]), /role="alert"/);
});
