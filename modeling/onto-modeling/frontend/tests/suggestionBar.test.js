import test from 'node:test';
import assert from 'node:assert/strict';
import {
  barItems, needsRefetch, pickSuggestions, replyNextStep, staleSuggestions, suggestionBarHidden, suggestionsChanged, suggestionsForReply,
} from '../src/pages/workbench/suggestionModel.js';

const sug = (mode, rev, primary = null) => ({ mode, primary, secondary: [], all_commands: true, note: null, rev });

test('回答末尾跟随当前主建议，变更卡不影响定位，未完成的轮次不显示', () => {
  const validate = { id: 'refresh:core.validate', label: '校验', action: { type: 'send', command: '/ontology-validate' } };
  const current = { ...sug('normal', 5, validate), note: '求解契约有变化' };
  const state = { session: { state: 'idle' }, order: ['old', 'user', 'reply', 'changes'], items: {
    old: { kind: 'assistant', text_md: '上一轮' }, user: { kind: 'user' },
    reply: { kind: 'assistant', text_md: '已完成修改' }, changes: { kind: 'card' },
  } };
  const trace = [{ id: 'trace.trace', state: 'stale' }];
  assert.deepEqual(replyNextStep(state, current, trace), {
    key: 'reply', label: '校验', detail: '求解契约有变化，请先重新校验，通过后再进行场景模拟。',
  });
  assert.equal(replyNextStep(state, current, []).detail, '求解契约有变化。');
  assert.equal(replyNextStep(state, sug('interrupted', 7, validate)), null);
  assert.equal(replyNextStep({ ...state, session: { state: 'running' } }, current), null);
  state.items.reply.streaming = true;
  assert.equal(replyNextStep(state, current), null);
  state.order = ['old', 'user'];
  assert.equal(replyNextStep(state, current), null);
});

test('合成问题卡超时后仍需用户选择，两处都引导回复，失效卡和后续命令不再作为主操作', () => {
  const validate = { label: '校验', action: { type: 'send', command: '/ontology-validate' } };
  const current = { ...sug('normal', 5, validate), note: '对象有变化', secondary: [{ label: '场景模拟' }] };
  const state = { session: { state: 'idle' }, order: ['user', 'card', 'ask', 'changes'], items: {
    user: { kind: 'user' }, card: { kind: 'question', state: 'withdrawn', withdrawn_reason: '等待回答超时' },
    ask: { kind: 'assistant', text_md: '有两种处理方式。\n\n你告诉我选哪个方向，我就继续修改并重新检查。' },
    changes: { kind: 'card' },
  } };
  const next = replyNextStep(state, current, [{ id: 'trace.trace', state: 'stale' }]);
  assert.equal(next.key, 'ask');
  assert.equal(next.label, '回答问题');
  assert.match(next.detail, /超时.*输入框/);
  const bar = barItems(suggestionsForReply(current, next));
  assert.deepEqual(bar.items.map((entry) => entry.label), ['回答问题']);
  assert.deepEqual(bar.items[0].action, { type: 'focus_reply' });
  assert.equal(bar.note, null);
  state.order.push('answer');
  state.items.answer = { kind: 'user', text: '选第一种' };
  assert.equal(replyNextStep(state, current), null);
  state.order.push('done');
  state.items.done = { kind: 'assistant', text_md: '已经按第一种方式处理。' };
  const after = replyNextStep(state, current);
  assert.equal(after.label, '校验');
  assert.equal(suggestionsForReply(current, after), current);
});

test('明确等答复才优先提示回答，普通追问、旧问题、示例、失败和有效决策卡保留原有引导', () => {
  const current = sug('normal', 8, { label: '校验', action: { type: 'send', command: '/ontology-validate' } });
  const state = { session: { state: 'idle' }, order: ['last'], items: { last: { kind: 'assistant' } } };
  for (const text of ['请确认采用哪种方式，我再开始更新。', '等你回复后再继续处理。',
    '请先确认是否沿用原来的处理方式？', '请明确选第一种还是第二种。', '等待你的选择后再继续。']) {
    state.items.last.text_md = text;
    assert.equal(replyNextStep(state, current).action.type, 'focus_reply');
  }
  assert.equal(replyNextStep(state, sug('normal', 10)).label, '回答问题');
  for (const text of ['已完成。如果需要，我也可以继续整理。', '是否需要我再生成一张表？',
    '已完成。\n\n> 请确认选哪个，我再继续。', '已完成。\n\n```\n请确认选哪个，我再继续。\n```']) {
    state.items.last.text_md = text;
    assert.equal(replyNextStep(state, current).label, '校验');
  }
  state.items.last.text_md = '请确认采用哪种方式，我再继续。';
  for (const mode of ['waiting_decision', 'interrupted', 'failed', 'autobuild_controls']) {
    const special = { ...current, mode };
    assert.equal(replyNextStep(state, special), null);
    assert.equal(suggestionsForReply(special, null), special);
  }
  assert.equal(suggestionBarHidden(current, 'waiting_user'), true);
});

test('自主构建结束、确认、清空复核后即使流程节点未变也会重新获取建议', () => {
  assert.equal(suggestionsChanged({ type: 'autobuild.finished' }), true);
  assert.equal(suggestionsChanged({ type: 'project.updated', data: { fields: ['build_mode'] } }), true);
  assert.equal(suggestionsChanged({ type: 'inbox.updated', data: { removed: ['review:run-example:high'] } }), true);
  assert.equal(suggestionsChanged({ type: 'inbox.updated', data: { removed: ['decision:item-example'] } }), false);
  assert.equal(suggestionsChanged({ type: 'flow.updated', data: { suggestions_changed: false } }), false);
});

test('建议条：推来的和刷新取到的取版本号大的那份，旧历史没有版本号按 0 算', () => {
  const pushed = sug('normal', 10);
  const fetched = sug('interrupted', 12);
  assert.equal(pickSuggestions(pushed, fetched), fetched);
  assert.equal(pickSuggestions(sug('normal', 20), fetched).rev, 20);
  assert.equal(pickSuggestions({ mode: 'interrupted', primary: null, secondary: [] }, fetched), fetched, '旧历史里的那份让给刷新取到的');
  assert.equal(pickSuggestions(null, fetched), fetched);
  assert.equal(pickSuggestions(pushed, null), pushed);
  assert.equal(pickSuggestions(null, null), null);
});

test('建议条：运行中（排队、连接中）不显示，自主构建的运行控制照常显示', () => {
  assert.equal(suggestionBarHidden(sug('normal', 1), 'running'), true);
  assert.equal(suggestionBarHidden(sug('normal', 1), 'connecting'), true);
  assert.equal(suggestionBarHidden(sug('normal', 1), 'queued'), true);
  assert.equal(suggestionBarHidden(sug('running', 1), 'idle'), true);
  assert.equal(suggestionBarHidden(sug('autobuild_controls', 1), 'running'), false);
  assert.equal(suggestionBarHidden(sug('waiting_decision', 1), 'waiting_user'), false, '等你回答时给「去回答」');
  assert.equal(suggestionBarHidden(null, 'idle'), false, '没有建议时还留「全部命令」');
  assert.equal(needsRefetch(sug('running', 1), 'idle'), true);
  assert.equal(needsRefetch(sug('running', 1), 'running'), false);
  assert.equal(needsRefetch(sug('normal', 1), 'idle'), false);
});

test('建议条：点下去之前情况变了（suggestion_stale），换上接口带回的那份', () => {
  const fresh = sug('normal', 30);
  assert.equal(staleSuggestions({ code: 'suggestion_stale', details: { reason: '这一步已经不是中断状态', suggestions: fresh } }), fresh);
  assert.equal(staleSuggestions({ code: 'session_busy', details: {} }), null);
  assert.equal(staleSuggestions(null), null);
});


test('建议条：按钮就是节点名或变体名，原因只在说明行；最多 2 个次选，历史里的「确认生效」不画', () => {
  const item = (id, label, extra = {}) => ({ id, label, action: { type: 'send', command: '/x' }, reason: '对象有变化', ...extra });
  const bar = barItems({
    ...sug('normal', 3, item('trace', '场景模拟')),
    secondary: [item('interactive', '交互模拟'), item('merge', '确认生效', { action: { type: 'merge_changeset' } }), item('mock', '生成示例数据'), item('more', '多出来的')],
    note: '对象有变化',
  });
  assert.deepEqual(bar.items.map((x) => [x.label, !!x.isPrimary]), [['场景模拟', true], ['交互模拟', false], ['生成示例数据', false]]);
  assert.ok(bar.items.every((x) => !x.label.includes('对象有变化')));
  assert.equal(bar.note, '对象有变化');
  assert.deepEqual(barItems(null), { items: [], note: null });
  assert.deepEqual(barItems(sug('normal', 1, item('m', '确认生效', { action: { type: 'merge_changeset' } }))).items, []);
});
