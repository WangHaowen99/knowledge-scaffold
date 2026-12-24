// Synthetic input exercises the real dialog's change and submit handlers.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { runInNewContext } from 'node:vm';
import test from 'node:test';
import { build } from 'esbuild';

const compiled = await build({
  entryPoints: [fileURLToPath(new URL('../src/pages/publish/PublishSummaryDialog.jsx', import.meta.url))],
  bundle: true, write: false, platform: 'node', format: 'cjs', jsx: 'automatic', packages: 'external',
  plugins: [{ name: 'dialog-ui', setup(builder) {
    builder.onResolve({ filter: /ui\/index\.jsx$/ }, () => ({ path: 'dialog-ui', external: true }));
  } }],
});
const nodeRequire = createRequire(import.meta.url);

function dialog(busy = false) {
  const state = [];
  const calls = [];
  let cursor = 0;
  const module = { exports: {} };
  function require(name) {
    if (name === 'dialog-ui') return { Modal: 'Modal', Button: 'Button', cx: (...items) => items.filter(Boolean).join(' ') };
    if (name !== 'react') return nodeRequire(name);
    return { useEffect() {}, useState(initial) {
      const index = cursor++;
      if (!(index in state)) state[index] = initial;
      return [state[index], (value) => { state[index] = value; }];
    } };
  }
  runInNewContext(compiled.outputFiles[0].text, { module, exports: module.exports, require });
  function render() {
    cursor = 0;
    const tree = module.exports.default({ open: true, busy, onConfirm: (value) => calls.push(value) });
    const elements = [];
    function visit(node) {
      if (Array.isArray(node)) return node.forEach(visit);
      if (!node?.props) return;
      elements.push(node);
      visit(node.props.children);
      visit(node.props.foot);
    }
    visit(tree);
    return elements;
  }
  const find = (predicate) => render().find(predicate);
  return {
    calls,
    input: () => find((node) => node.type === 'textarea'),
    publish: () => find((node) => node.type === 'Button' && node.props.kind === 'primary'),
    skip: () => find((node) => node.type === 'Button' && node.props.kind === 'ghost'),
    ai: () => find((node) => node.type === 'button' && node.props.children === 'AI 生成'),
    alert: () => find((node) => node.props.role === 'alert'),
    change: (text) => find((node) => node.type === 'textarea').props.onChange({ target: { value: text } }),
  };
}

for (const length of [1, 999, 1000]) {
  test(`manual summary preserves all ${length} characters`, () => {
    const view = dialog();
    const text = '测'.repeat(length);
    view.change(text);
    assert.equal(view.publish().props.disabled, false);
    view.publish().props.onClick();
    assert.equal(view.calls[0].summary_text, text);
  });
}

test('overlong pasted input is preserved, explained and rejected even by a direct submit', () => {
  const view = dialog();
  const text = '测'.repeat(1001);
  view.change(text);
  assert.equal(view.input().props.value, text);
  assert.equal(view.publish().props.disabled, true);
  assert.ok(view.alert());
  view.publish().props.onClick();
  assert.equal(view.calls.length, 0);
  view.change('已缩短的合成摘要');
  assert.equal(view.publish().props.disabled, false);
  assert.equal(view.alert(), undefined);
  view.publish().props.onClick();
  assert.equal(view.calls[0].summary_text, '已缩短的合成摘要');
});

test('empty manual input is rejected without silently selecting skip', () => {
  const view = dialog();
  view.change(' \n ');
  assert.equal(view.publish().props.disabled, true);
  view.publish().props.onClick();
  assert.equal(view.calls.length, 0);
});

test('skip and AI generation remain explicit choices with overlong manual text', () => {
  const view = dialog();
  view.change('测'.repeat(1001));
  view.skip().props.onClick();
  assert.equal(view.calls[0].summary_mode, 'rule');
  view.ai().props.onClick();
  assert.equal(view.publish().props.disabled, false);
  view.publish().props.onClick();
  assert.equal(view.calls[1].summary_mode, 'ai');
});

test('length uses trimmed Unicode characters, matching the backend', () => {
  const view = dialog();
  const text = '😀'.repeat(1000);
  view.change(`  ${text}\n`);
  assert.equal(view.publish().props.disabled, false);
  view.publish().props.onClick();
  assert.equal(view.calls[0].summary_text, text);
  view.change(text + '测');
  assert.equal(view.publish().props.disabled, true);
});

test('busy dialog does not dispatch either publishing choice', () => {
  const view = dialog(true);
  view.change('合成摘要');
  view.publish().props.onClick();
  view.skip().props.onClick();
  assert.equal(view.calls.length, 0);
});
