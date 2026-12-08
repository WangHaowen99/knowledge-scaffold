// Synthetic version detail states rendered with the production component and UI.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { runInNewContext } from 'node:vm';
import test from 'node:test';
import { build } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const source = await readFile(new URL('../src/pages/versions/VersionsPage.jsx', import.meta.url), 'utf8');
const start = source.indexOf('function VersionDetail(');
const end = source.indexOf('\nfunction Lines(', start);
assert.ok(start >= 0 && end > start);
const compiled = await build({
  stdin: {
    loader: 'jsx',
    contents: `
      import { Button, Chip, Icon, Note, St, cx } from './src/ui/index.jsx';
      import { versionTitle } from './src/lib/versionHistory.js';
      import { changeText, entryPath, knownChanges, otherChanges, reviewView, srcClass, srcLabel, targetLabel, versionSub } from './src/pages/versions/versionsModel.js';
      ${source.slice(start, end)}
      export { VersionDetail };
    `,
    resolveDir: fileURLToPath(new URL('..', import.meta.url)),
  },
  bundle: true, write: false, platform: 'node', format: 'cjs', jsx: 'automatic', packages: 'external',
});
const module = { exports: {} };
runInNewContext(compiled.outputFiles[0].text, { module, exports: module.exports, require: createRequire(import.meta.url) });
const { VersionDetail } = module.exports;
const version = { commit: 'a'.repeat(40), n: 2, summary: 'Synthetic version', can_tag: false, can_revert: false };
const render = (props = {}) => renderToStaticMarkup(createElement(VersionDetail, { v: version, ...props }));

test('a failed detail read shows an alert and retry instead of indefinite loading', () => {
  const html = render({ error: 'Synthetic service error', onRetry() {} });
  assert.match(html, /role="alert"/);
  assert.ok(html.includes('版本改动读取失败：Synthetic service error'));
  assert.match(html, /<button[^>]*>重试<\/button>/);
  assert.ok(!html.includes('正在读取'));
  assert.ok(!html.includes('这一版没有改'));
});

test('retry and an empty successful result have distinct states', () => {
  assert.ok(render().includes('正在读取'));
  const html = render({ detail: { commit: version.commit, changes: [] } });
  assert.ok(html.includes('这一版没有改'));
  assert.ok(!html.includes('正在读取'));
  assert.ok(!html.includes('读取失败'));
});

test('an old selected version cannot supply changes for the new selection', () => {
  const html = render({ detail: { commit: 'b'.repeat(40), changes: [] } });
  assert.ok(html.includes('正在读取'));
  assert.ok(!html.includes('这一版没有改'));
});
