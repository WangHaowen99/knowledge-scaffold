// Synthetic conversations: the host receipt is independent of the assistant's wording.
import assert from 'node:assert/strict';
import test from 'node:test';
import { applyEvents, initialConversation, prependHistory } from '../src/state/conversation.js';
import { publishSharingWarning, syncFailed, userSync } from '../src/pages/publish/sharingModel.js';

const message = (id, turn) => ({ id: String(id), type: 'message.assistant', data: {
  message_id: `a-${id}`, turn_id: turn, text_md: '检查仍有提示，本轮未提交。',
} });
const receipt = { state: 'merged', commit: 'synthetic_commit', version_label: 'v0.4', text: '已保存到项目版本 v0.4' };
const card = (id, saved = receipt) => ({ id: String(id), type: 'card.updated', data: {
  card_id: 'rc-cs-1-1', card_type: 'round_changes', changeset_id: 'cs-1',
  turn_ids: ['turn-1'], save_receipt: saved,
} });

test('host settlement attaches only to its own turn and updates after a revert', () => {
  const initial = applyEvents(initialConversation(), [message(1, 'turn-1'), message(2, 'turn-2'), card(3)]);
  assert.deepEqual(initial.items['asst:a-1'].save_receipt, receipt);
  assert.equal(initial.items['asst:a-2'].save_receipt, undefined);
  assert.match(initial.items['asst:a-1'].text_md, /未提交/); // Preserve the model's original evidence.
  const reverted = { state: 'reverted', text: '本轮修改已撤回' };
  const updated = applyEvents(initial, [card(4, reverted)]);
  assert.deepEqual(updated.items['asst:a-1'].save_receipt, reverted);
});

test('loading earlier messages and replaying the same history retain the final receipt', () => {
  const later = applyEvents(initialConversation(), [card(3)]);
  const paged = prependHistory(later, [message(1, 'turn-1'), message(2, 'turn-2')]);
  const full = applyEvents(initialConversation(), [message(1, 'turn-1'), message(2, 'turn-2'), card(3)]);
  assert.deepEqual(paged.items['asst:a-1'].save_receipt, full.items['asst:a-1'].save_receipt);
  assert.equal(paged.items['asst:a-2'].save_receipt, undefined);
});

test('shared authorization waiting for a direct user is distinct from publication failure', () => {
  const sharing = { status: 'awaiting_user', pending: { operator_a: 'grant' },
    results: { operator_a: { status: 'awaiting_user', error: '待登录用户授权' } } };
  assert.equal(syncFailed(sharing), true);
  assert.match(publishSharingWarning(sharing), /知识包已发布.*待登录用户处理/);
  assert.equal(userSync(sharing, 'operator_a').retry, '重试授权');
  assert.equal(userSync(sharing, 'operator_a').reason, '待登录用户授权');
  assert.equal(publishSharingWarning({ status: 'synced' }), '');
});
