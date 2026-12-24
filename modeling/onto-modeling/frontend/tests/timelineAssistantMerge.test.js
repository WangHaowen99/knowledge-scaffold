// Synthetic messages exercise simulation guidance together with final host save receipts.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { runInNewContext } from 'node:vm';
import test from 'node:test';
import { build } from 'esbuild';

const compiled = await build({
  entryPoints: [fileURLToPath(new URL('../src/pages/workbench/Timeline.jsx', import.meta.url))],
  bundle: true, write: false, platform: 'node', format: 'cjs', jsx: 'automatic', packages: 'external',
  plugins: [{ name: 'timeline-dependencies', setup(builder) {
    builder.onResolve({ filter: /^\.\.?\// }, (args) => (
      args.path.endsWith('/simulationModel.js') ? undefined : { path: args.path, external: true }
    ));
  } }],
});
const nodeRequire = createRequire(import.meta.url);

function timeline() {
  const module = { exports: {} };
  const copied = [];
  let compare;
  function require(name) {
    if (name === 'react') return {
      memo(component, equal) { compare = equal; return component; },
      useState(value) { return [value, () => {}]; },
    };
    if (name === '../../ui/index.jsx') return { Icon: 'Icon' };
    if (name === './parts.jsx') return { Md: 'Markdown' };
    if (name.startsWith('.')) return {};
    return nodeRequire(name);
  }
  runInNewContext(compiled.outputFiles[0].text, {
    module, exports: module.exports, require, setTimeout() {},
    navigator: { clipboard: { async writeText(text) { copied.push(text); } } },
  });
  return {
    copied,
    compare: (before, after) => compare(before, after),
    render(item, nextStep) {
      const component = module.exports.AssistantItem({ it: item, ctx: { nextStep } });
      return component.type(component.props);
    },
  };
}

function elements(node) {
  if (Array.isArray(node)) return node.flatMap(elements);
  return node?.props ? [node, ...elements(node.props.children)] : [];
}

function text(node) {
  if (Array.isArray(node)) return node.map(text).join('');
  return node?.props ? text(node.props.children) : (typeof node === 'string' ? node : '');
}

const nextStep = { key: 'reply', label: '回答问题', detail: '请在输入框确认合成条件。' };
const receipt = { state: 'merged', text: '已保存到项目版本 v0.4' };
const item = {
  kind: 'assistant', key: 'reply', save_receipt: receipt,
  text_md: '### 请确认模拟条件\n\n合成订单等待确认。\n\n#### 查看数据依赖\n\n合成数量为 3。',
};

test('assistant renders the host receipt, simulation disclosure and next step together', () => {
  const nodes = elements(timeline().render(item, nextStep));
  assert.match(text(nodes.find((node) => node.props.role === 'status')), /平台最终保存结果.*v0\.4/);
  const disclosure = nodes.find((node) => node.type === 'details');
  assert.equal(disclosure.props.children[0].type, 'summary');
  assert.equal(text(disclosure.props.children[0]), '查看数据依赖');
  assert.equal(disclosure.props.children[1].props.text, '合成数量为 3。');
  const body = nodes.find((node) => node.type === 'Markdown');
  assert.match(body.props.text, /合成订单等待确认/);
  assert.doesNotMatch(body.props.text, /查看数据依赖|合成数量/);
  assert.match(text(nodes.find((node) => node.props.className === 'wb-next-step')), /回答问题.*输入框/);
});

test('copy keeps the original answer, save receipt and guidance without reference markers', async () => {
  const view = timeline();
  const source = { ...item, text_md: item.text_md + '\n[[合成引用]][^1]' };
  const copy = elements(view.render(source, nextStep)).find((node) => node.type === 'span' && node.props.onClick);
  await copy.props.onClick();
  assert.equal(view.copied.length, 1);
  assert.match(view.copied[0], /合成数量为 3/);
  assert.match(view.copied[0], /平台最终保存结果：已保存到项目版本 v0\.4/);
  assert.match(view.copied[0], /下一步 · 回答问题。请在输入框确认合成条件。/);
  assert.doesNotMatch(view.copied[0], /\[\[|\]\]|\[\^1\]/);
});

test('memo comparison refreshes receipt and guidance changes with unchanged answer text', () => {
  const view = timeline();
  const before = { item, nextStep };
  assert.equal(view.compare(before, { item: { ...item }, nextStep: { ...nextStep } }), true);
  assert.equal(view.compare(before, { ...before, item: { ...item, save_receipt: { state: 'reverted', text: '已撤回' } } }), false);
  assert.equal(view.compare(before, { ...before, nextStep: { ...nextStep, label: '校验' } }), false);
  assert.equal(view.compare(before, { ...before, nextStep: { ...nextStep, detail: '合成条件已更新。' } }), false);
});

test('ordinary answers remain unchanged without a receipt or simulation prompt', async () => {
  const view = timeline();
  const nodes = elements(view.render({ kind: 'assistant', key: 'ordinary', text_md: '合成回复。' }));
  assert.equal(nodes.find((node) => node.type === 'Markdown').props.text, '合成回复。');
  assert.equal(nodes.some((node) => node.props.role === 'status' || node.type === 'details'), false);
  await nodes.find((node) => node.type === 'span' && node.props.onClick).props.onClick();
  assert.equal(view.copied[0], '合成回复。');
});
