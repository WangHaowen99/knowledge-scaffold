import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { addLocalUser, applyEvent, applyEvents, dropLocalUser, initialConversation } from '../src/state/conversation.js';
import { pendingSimulation, simulationPrompt } from '../src/pages/workbench/simulationModel.js';

// 用命令里的预览模板验证工作台实际接收的 Markdown 格式，业务内容使用合成数据。
const command = readFileSync(new URL('../../assets/packs/trace/commands/ontology-trace-interactive.md', import.meta.url), 'utf8');
const preview = command.split('```').find((part) => part.trimStart().startsWith('### 请确认模拟条件'));
const supplement = '### 请补充模拟条件\n\n是否允许拆分合成订单？';
const start = (text = preview) => applyEvents(initialConversation(), [
  { type: 'message.user', data: { message_id: 'u1', command: '/ontology-trace-interactive' } },
  { type: 'progress', data: { group_id: 'g1', state: 'done', title: '交互模拟', desc: '已完成 1 步' } },
  { type: 'message.assistant', data: { message_id: 'a1', text_md: text } },
]);

test('整体确认给出可直接回复的业务条件，字段放在独立的折叠部分', () => {
  for (const newline of ['\n', '\r\n']) {
    const prompt = simulationPrompt(preview.replace(/\r?\n/g, newline));
    assert.equal(prompt.confirm, true);
    assert.match(prompt.body, /下方输入框回复.*按推荐条件模拟/);
    assert.match(prompt.body, /需要确认的业务情况.*本次模拟条件.*其他可选情况/);
    assert.doesNotMatch(prompt.body, /对象字段|查看数据依赖/);
    assert.match(prompt.dependencies, /对象字段/);
  }
  const state = start();
  assert.deepEqual(pendingSimulation(state), {
    status: '等待确认模拟条件', reply: '按推荐条件模拟', progressKey: 'progress:g1',
  });
  assert.equal(state.items['progress:g1'].state, 'done');
});

test('缺条件时只请用户回答，不提供整体确认', () => {
  assert.ok(command.includes('### 请补充模拟条件'));
  assert.deepEqual(pendingSimulation(start(supplement)), {
    status: '等待补充模拟条件', reply: null, progressKey: 'progress:g1',
  });
  assert.equal(pendingSimulation(start(supplement + ' 请勿回复按推荐条件模拟。')).reply, null);
  assert.equal(pendingSimulation(start('## 请确认模拟条件\n\n请说明采用哪种情况。')).reply, null);
});

test('只在等待回复时展示，用户发送即收起，发送失败恢复', () => {
  const state = start();
  const sent = addLocalUser(state, 'u2', '按推荐条件模拟');
  assert.equal(pendingSimulation(sent), null);
  assert.deepEqual(pendingSimulation(dropLocalUser(sent, 'u2')), pendingSimulation(state));
  for (const event of [
    { type: 'session.state', data: { state: 'running' } },
    { type: 'message.delta', data: { message_id: 'a2', text: preview } },
    { type: 'message.assistant', data: { message_id: 'a2', text_md: '推演已结束。' } },
    { type: 'session.error', data: { error_id: 'e1' } },
    { type: 'session.interrupted' },
  ]) assert.equal(pendingSimulation(applyEvent(state, event)), null);
});

test('后续轮次没有工具步骤时保留提问，不改写上一轮进度', () => {
  const state = applyEvents(start(supplement), [
    { type: 'message.user', data: { message_id: 'u2', text: '允许拆分' } },
    { type: 'message.assistant', data: { message_id: 'a2', text_md: preview } },
  ]);
  assert.deepEqual(pendingSimulation(state), { status: '等待确认模拟条件', reply: '按推荐条件模拟' });
});

test('普通消息、引用与示例保留原文', () => {
  for (const text of ['#### 查看数据依赖\n示例', '格式示例\n' + preview, '> ' + supplement, '已按推荐条件模拟。']) {
    assert.equal(simulationPrompt(text), null);
    assert.equal(pendingSimulation(start(text)), null);
  }
});
