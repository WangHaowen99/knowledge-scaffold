// 全部使用合成对照项和消息，验证弹窗重开、对话历史恢复及失败重试。
import assert from 'node:assert/strict';
import test from 'node:test';
import {
  ackLocalUser, addLocalUser, applyEvent, applyEvents, dropLocalUser, initialConversation, prependHistory,
} from '../src/state/conversation.js';
import { earlierReconcileMessages, itemActions, reconcileAsk, reconcileSubmissions } from '../src/pages/workbench/reconcile/reconcileModel.js';

const row = {
  id: 'column:demo_table.demo_field', kind: 'column', category: 'table_extra', reason: 'pending',
  table: 'demo_table', column: 'demo_field', evidence: '合成字段说明', candidates: [], decision: null,
};
const prompt = reconcileAsk(row);
const message = (id, text = prompt) => ({
  id: String(id), type: 'message.user', data: { message_id: `message-${id}`, text },
});

test('关闭弹窗重开、页面重载后，从持久对话历史恢复已提交状态', () => {
  const history = [message(1), { id: '2', type: 'message.assistant', data: { message_id: 'reply-1', text_md: '处理中' } }];
  const state = applyEvents(initialConversation(), history);
  assert.equal(reconcileSubmissions(state).get(prompt), 'submitted');
  const reloaded = applyEvents(initialConversation(), JSON.parse(JSON.stringify(history)));
  assert.equal(reconcileSubmissions(reloaded).get(prompt), 'submitted');
  assert.equal(reconcileSubmissions(initialConversation()).has(prompt), false, '另一条对话不继承提交状态');
});

test('长对话可恢复首屏以外的提交，并识别较新一页里单独出现的撤回事件', async () => {
  const withdrawn = { id: '450', type: 'message.delivery', data: { message_id: 'message-1', state: 'returned' } };
  const pages = {
    600: { items: [withdrawn], has_more: true, first_seq: 450 },
    450: { items: [message(1), message(5, '普通合成消息')], has_more: false },
  };
  const api = { messages: async (_pid, _cid, query) => pages[query.before_seq] };
  const history = await earlierReconcileMessages(api, 'project_alpha', 'conversation_demo', 600);
  assert.deepEqual(history, [message(1), withdrawn]);
  assert.equal(reconcileSubmissions(initialConversation(), history).has(prompt), false);

  const recent = applyEvents(initialConversation(), [withdrawn]);
  assert.equal(reconcileSubmissions(recent, [message(1)]).has(prompt), false);
  const paged = prependHistory(recent, [message(1)]);
  assert.equal(paged.items['msg:message-1'].delivery_state.state, 'returned');
  assert.deepEqual(paged.unseenDeliveries, {});
  assert.equal(reconcileSubmissions(initialConversation(), [message(1)]).get(prompt), 'submitted');
});

test('历史加载失败和取消不把未知状态当作未提交，也不无限重试同一页', async () => {
  const fail = { messages: async () => { throw new Error('合成读取失败'); } };
  await assert.rejects(earlierReconcileMessages(fail, 'project_alpha', 'conversation_demo', 600), /合成读取失败/);
  const invalid = { messages: async () => ({ items: [], first_seq: 600, has_more: true }) };
  await assert.rejects(earlierReconcileMessages(invalid, 'project_alpha', 'conversation_demo', 600), /请重试/);
  const cancelled = await earlierReconcileMessages(fail, 'project_alpha', 'conversation_demo', 600, () => false);
  assert.deepEqual(cancelled, []);
});

test('请求未确认时为提交中，失败后可重试，成功确认后无需等待推送', () => {
  const sending = addLocalUser(initialConversation(), 'local-1', prompt);
  assert.equal(reconcileSubmissions(sending).get(prompt), 'submitting');
  assert.equal(reconcileSubmissions(dropLocalUser(sending, 'local-1')).has(prompt), false);
  const accepted = ackLocalUser(sending, 'local-1', 'message-1');
  assert.equal(reconcileSubmissions(accepted).get(prompt), 'submitted');
  const delivered = applyEvent(accepted, message(1));
  assert.equal(reconcileSubmissions(delivered).get(prompt), 'submitted');
  assert.equal(delivered.order.length, 1, '服务端回传替换本地消息');
});

test('已经撤回的消息不算提交，重新发送成功后恢复已提交', () => {
  const returned = applyEvents(initialConversation(), [
    message(1), { id: '2', type: 'message.delivery', data: { message_id: 'message-1', state: 'returned' } },
  ]);
  assert.equal(reconcileSubmissions(returned).has(prompt), false);
  const resent = applyEvent(returned, message(3));
  assert.equal(reconcileSubmissions(resent).get(prompt), 'submitted');
});

test('其他条目不受影响；证据、候选或原因变化后可以重新提交', () => {
  const state = applyEvents(initialConversation(), [message(1), message(2, '普通合成消息')]);
  const submissions = reconcileSubmissions(state);
  assert.equal(submissions.size, 1);
  for (const changed of [
    { column: 'other_field' }, { evidence: '合成新证据' },
    { candidates: [{ object: 'demo_object', attribute: 'demo_attribute' }] }, { reason: 'suggest_add' },
  ]) assert.equal(submissions.has(reconcileAsk({ ...row, ...changed })), false);
});

test('已提交的条目在助手结束后仍未解决时可以继续处理，并保留用户决定入口', () => {
  // 合成数据：提交记录只能证明已发送，不能证明对照项已经解决。
  const item = { ...row, kind: 'column', category: 'table_extra', reason: 'pending' };
  const running = itemActions(item, { submission: 'active', sessionState: 'running' });
  assert.equal(running.find((a) => a.key === 'ask').disabled, true);
  assert.equal(running.find((a) => a.key === 'decide').disabled, false);
  for (const sessionState of ['idle', 'error', 'closed']) {
    const actions = itemActions(item, { submission: 'submitted', sessionState });
    assert.equal(actions.find((a) => a.key === 'ask').label, '继续处理');
    assert.equal(actions.find((a) => a.key === 'ask').disabled, false);
    assert.equal(actions.find((a) => a.key === 'decide').label, '不需要');
  }
  assert.ok(itemActions(item, { stale: true, submission: 'submitted' }).every((a) => a.disabled));
  assert.ok(itemActions(item, { submission: 'submitting' }).every((a) => a.disabled));
  const retrying = addLocalUser(applyEvents(initialConversation(), [message(1)]), 'local-retry', prompt);
  assert.equal(reconcileSubmissions(retrying).get(prompt), 'submitting');
  assert.equal(reconcileSubmissions(dropLocalUser(retrying, 'local-retry')).get(prompt), 'submitted');
});

test('两行以前都发过：只重发第一行时，第二行历史记录不冒充本轮处理中', () => {
  const other = reconcileAsk({ ...row, id: 'table:synthetic_other', kind: 'table', table: 'synthetic_other', column: null });
  const state = applyEvents(initialConversation(), [
    message(1), message(2, other),
    { id: '3', type: 'session.state', data: { state: 'idle' } },
    message(4), { id: '5', type: 'session.state', data: { state: 'running' } },
  ]);
  const submitted = reconcileSubmissions(state);
  assert.equal(submitted.get(prompt), 'active');
  assert.equal(submitted.get(other), 'submitted');
  const actions = (text) => itemActions(row, { submission: submitted.get(text), sessionState: 'running' }).find((a) => a.key === 'ask');
  assert.equal(actions(prompt).label, '已提交给助手');
  assert.equal(actions(prompt).disabled, true);
  assert.equal(actions(other).label, '继续处理');
  assert.equal(actions(other).disabled, false);
  const ended = applyEvent(state, { id: '6', type: 'session.state', data: { state: 'idle' } });
  assert.equal(reconcileSubmissions(ended).get(prompt), 'submitted');
});

test('首屏外的轮次结束也限定提交范围；旧请求撤回后可以重试', async () => {
  const other = reconcileAsk({ ...row, column: 'synthetic_other' });
  const history = [message(1, other), { id: '10', type: 'session.state', data: { state: 'idle' } }];
  const api = { messages: async () => ({ items: history, has_more: false }) };
  const earlier = await earlierReconcileMessages(api, 'project_alpha', 'conversation_demo', 100);
  assert.deepEqual(earlier, history);
  const state = applyEvents(initialConversation(), [message(101), { id: '102', type: 'session.state', data: { state: 'running' } }]);
  const submissions = reconcileSubmissions(state, earlier);
  assert.equal(submissions.get(prompt), 'active');
  assert.equal(submissions.get(other), 'submitted');
  const paged = prependHistory(state, history);
  assert.equal(paged.lastTurnEndSeq, 10);
  assert.equal(reconcileSubmissions(paged).get(other), 'submitted');
});

test('本轮排队的插话保持处理中；新一轮普通消息不重新激活旧对照行', () => {
  const state = applyEvents(initialConversation(), [
    message(1), { id: '2', type: 'session.state', data: { state: 'idle' } },
    message(3, '合成普通请求'), { id: '4', type: 'session.state', data: { state: 'running' } },
  ]);
  assert.equal(reconcileSubmissions(state).get(prompt), 'submitted');
  const steer = { ...message(5), data: { ...message(5).data, delivery: 'steer' } };
  assert.equal(reconcileSubmissions(applyEvent(state, steer)).get(prompt), 'active');
  const returned = applyEvents(state, [steer, { id: '6', type: 'message.delivery', data: { message_id: 'message-5', state: 'returned' } }]);
  assert.equal(reconcileSubmissions(returned).get(prompt), 'submitted');
});
