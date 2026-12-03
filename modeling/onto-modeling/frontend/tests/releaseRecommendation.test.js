// Synthetic notification states from the release-list API, rendered on a fresh page.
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
    contents: "export { default as ReleaseRecommendation } from './src/pages/publish/ReleaseRecommendation.jsx'; export { AppCtx } from './src/app/context.js';",
    resolveDir: fileURLToPath(new URL('..', import.meta.url)),
  },
  bundle: true, write: false, platform: 'node', format: 'cjs', jsx: 'automatic', packages: 'external',
});
const module = { exports: {} };
runInNewContext(compiled.outputFiles[0].text, { module, exports: module.exports, require: createRequire(import.meta.url) });
const { ReleaseRecommendation, AppCtx } = module.exports;
const render = (recommendation, reason = '') => renderToStaticMarkup(createElement(AppCtx.Provider, { value: { api: {} } },
  createElement(ReleaseRecommendation, { projectId: 'project_alpha', releaseId: 'release_a', recommendation, reason, onChange() {} })));

test('a fresh render of a notified release keeps the notification action hidden', () => {
  const html = render('notified');
  assert.ok(html.includes('已通知下游'));
  assert.ok(!html.includes('通知下游更新'));
  assert.ok(html.includes('停止推荐'));
});

test('a stopped release shows its persisted reason and can be notified again', () => {
  const html = render('stopped', 'Synthetic correction');
  assert.ok(html.includes('已停止推荐：Synthetic correction'));
  assert.match(html, /<button(?![^>]*disabled)[^>]*>通知下游更新<\/button>/);
  assert.ok(!html.includes('确认停止推荐'));
});

test('an unnotified release offers notification; an unknown state cannot send one', () => {
  assert.match(render('unnotified'), /<button(?![^>]*disabled)[^>]*>通知下游更新<\/button>/);
  assert.ok(!render('unnotified').includes('停止推荐'));
  assert.match(render(undefined), /<button[^>]*disabled[^>]*>通知下游更新<\/button>/);
});
