import assert from 'node:assert/strict';
import test from 'node:test';
import * as F from '../src/api/mock/fixtures.js';
import { humanNodeItem, mainItems, runItems } from '../src/api/mock/inbox-data.js';
import { register as registerInbox } from '../src/api/mock/routes-inbox.js';
import { createRunStore } from '../src/api/mock/run3.js';
import {
  FILTERS, adoptedIndex, afterResolve, ageText, anchorLabel, answerDetail, changePointText, confirmLabel, confirmPlan, conflictPlan, impactName, keyAction, keyHints,
  kindStyle, pickHint, sortItems, stalePageAction, stepId, summarySub, todayRows, toggleOption,
} from '../src/pages/inbox/inboxModel.js';

test('conflict resolution requires an explicit side for every entity', () => {
  const entities = [{ id: 'object:synthetic' }, { id: 'operation:synthetic' }];
  assert.ok(conflictPlan(entities, {}).error);
  assert.ok(conflictPlan(entities, { 'object:synthetic': 'mainline' }).error);
  assert.deepEqual(conflictPlan(entities, {
    'object:synthetic': 'mainline', 'operation:synthetic': 'changeset',
  }), { action: 'resolve', body: { choices: [
    { target: 'object:synthetic', keep: 'mainline' }, { target: 'operation:synthetic', keep: 'changeset' },
  ] } });
  assert.ok(confirmPlan({ kind: 'changeset_conflict', actions: ['resolve', 'dismiss'] }, {}).error);
});

test('failed scenario opens its evidence without silently dismissing it', () => {
  const item = { kind: 'scenario_failure', actions: ['dismiss'] };
  assert.equal(confirmLabel(item, { key: 'operation_a--1' }), '查看场景并复核');
  assert.deepEqual(confirmPlan(item, { key: 'operation_a--1' }), { action: 'view_scenario', body: {} });
});

test('多选保留多个答案，取消一项不清空其余项', () => {
  const detail = { multi: true, options: [{ id: 'one' }, { id: 'two' }, { id: 'custom', custom: true }] };
  let selected = toggleOption(null, 0, detail.options, true);
  selected = toggleOption(selected, 1, detail.options, true);
  assert.deepEqual(confirmPlan({ kind: 'decision' }, detail, selected, null), { action: 'answer', body: { option_ids: ['one', 'two'] } });
  selected = toggleOption(selected, 0, detail.options, true);
  assert.deepEqual(confirmPlan({ kind: 'decision' }, detail, selected, null).body, { option_ids: ['two'] });
  selected = toggleOption(selected, 2, detail.options, true);
  assert.ok(confirmPlan({ kind: 'decision' }, detail, selected, null).error);
  assert.deepEqual(confirmPlan({ kind: 'decision' }, detail, selected, 'Synthetic addition').body,
    { option_ids: ['two'], custom_text: 'Synthetic addition' });
  selected = toggleOption(selected, 2, detail.options, true);
  assert.deepEqual(confirmPlan({ kind: 'decision' }, detail, selected, 'Synthetic addition').body, { option_ids: ['two'] });
});

test('页面节点的过期事项前往对应页面，普通节点仍然刷新', () => {
  const item = { kind: 'stale' };
  const detail = { refresh_action: { page: 'publish', label: '前往发布' } };
  assert.deepEqual(stalePageAction(item, detail), detail.refresh_action);
  assert.equal(confirmLabel(item, detail), '前往发布');
  assert.equal(stalePageAction(item, {}), null);
  assert.equal(stalePageAction({ kind: 'decision' }, detail), null);
  assert.equal(confirmLabel(item, {}), '刷新并下一条');
});

const NOW = new Date(2026, 10, 1, 17, 30).getTime();
const at = (d, h, m) => new Date(2026, 10, d, h, m).toISOString();

test('时间文字：自主构建写运行号，其余写相对时间', () => {
  assert.equal(ageText({ run: { run_no: 3, at: at(1, 15, 42) } }, NOW), '运行 #3 · 15:42');
  assert.equal(ageText({ run: { run_no: 3, at: null } }, NOW), '运行 #3');
  assert.equal(ageText({ created_at: new Date(NOW - 18 * 60000).toISOString() }, NOW), '18 分钟前');
  assert.equal(ageText({ created_at: new Date(NOW - 62 * 60000).toISOString() }, NOW), '1 小时前');
  assert.equal(ageText({ created_at: at(1, 9, 10) }, NOW), '今天 09:10');
  assert.equal(ageText({ created_at: at(0 + 31, 17, 40).replace('-12-01', '-10-31') }, NOW), '昨天');
  assert.equal(ageText({ created_at: at(28, 10, 0).replace('-11-', '-10-') }, NOW), '10-28');
});

test('排序、上下条、处理完去哪', () => {
  const items = [{ id: 'a', created_at: at(1, 9, 0), slice: { name: '乙' } }, { id: 'b', created_at: at(1, 12, 0), slice: { name: '甲' } }, { id: 'c', created_at: at(1, 10, 0) }];
  assert.deepEqual(sortItems(items, 'default').map((x) => x.id), ['a', 'b', 'c']);
  assert.deepEqual(sortItems(items, 'newest').map((x) => x.id), ['b', 'c', 'a']);
  // F8 起不分段，没有「按段」排序；老链接里的 slice 按默认顺序
  assert.deepEqual(sortItems(items, 'slice').map((x) => x.id), ['a', 'b', 'c']);
  assert.equal(stepId(items, 'a', 1), 'b');
  assert.equal(stepId(items, 'c', 1), 'c');
  assert.equal(stepId(items, 'a', -1), 'a');
  assert.equal(stepId(items, 'zz', 1), 'a');
  assert.equal(afterResolve(items, 'a', 'c'), 'c');
  assert.equal(afterResolve(items, 'a', null), 'b');
  assert.equal(afterResolve(items, 'c', null), 'b');
  assert.equal(afterResolve([{ id: 'a' }], 'a', null), null);
});

test('键盘：J/K、1–4、E、↵、Esc；输入框里只认 ↵ 和 Esc', () => {
  assert.deepEqual(keyAction({ key: 'j' }), { type: 'move', dir: 1 });
  assert.deepEqual(keyAction({ key: 'K' }), { type: 'move', dir: -1 });
  assert.deepEqual(keyAction({ key: '3' }), { type: 'pick', index: 2 });
  assert.equal(keyAction({ key: '5' }), null);
  assert.deepEqual(keyAction({ key: 'e' }), { type: 'rewrite' });
  assert.deepEqual(keyAction({ key: 'Enter' }), { type: 'confirm' });
  assert.equal(keyAction({ key: 'k', metaKey: true }), null);
  assert.equal(keyAction({ key: 'j', inInput: true }), null);
  assert.deepEqual(keyAction({ key: 'Enter', inInput: true }), { type: 'confirm' });
  assert.equal(keyAction({ key: 'Enter', inInput: true, isComposing: true }), null);
  assert.deepEqual(keyAction({ key: 'Escape', inInput: true }), { type: 'cancel' });
});

test('确认并下一条：按类型发对应的动作，没选时提示', () => {
  const q = { options: [{ id: 'A', label: 'a' }, { id: 'B', label: 'b' }, { id: 'D', label: '其他', custom: true }] };
  assert.deepEqual(confirmPlan({ kind: 'decision' }, q, 1, null), { action: 'answer', body: { option_id: 'B' } });
  const decision = { kind: 'decision' };
  const direct = answerDetail(decision, { ...q, multi: true });
  assert.equal(direct.options.length, 2);
  assert.deepEqual(confirmPlan(decision, direct, [0], '合成补充').body, { option_ids: ['A'], custom_text: '合成补充' });
  assert.deepEqual(confirmPlan({ kind: 'suspension' }, { options: [], allow_custom: true }, null, '合成回答'),
    { action: 'answer', body: { custom_text: '合成回答' } });
  assert.deepEqual(confirmPlan({ kind: 'decision' }, q, 2, '  按门店取严 '), { action: 'answer', body: { custom_text: '按门店取严' } });
  assert.match(confirmPlan({ kind: 'decision' }, q, null, null).error, /先选一个选项/);
  assert.match(confirmPlan({ kind: 'decision' }, q, 2, '').error, /先写下你的方向/);
  const led = { chosen: '包含', options: [{ id: 'A', label: '不包含' }, { id: 'B', label: '包含冷链温度记录', recommended: true }] };
  assert.equal(adoptedIndex(led.options, led.chosen), 1);
  const review = { kind: 'review', source: 'autobuild' };
  assert.deepEqual(confirmPlan(review, answerDetail(review, led), null, '合成改判'),
    { action: 'rejudge', body: { custom_text: '合成改判' } });
  assert.deepEqual(confirmPlan({ kind: 'review' }, led, 1, null), { action: 'accept', body: {} });
  assert.deepEqual(confirmPlan({ kind: 'review' }, led, 0, null), { action: 'rejudge', body: { option_id: 'A' } });
  assert.deepEqual(confirmPlan({ kind: 'review' }, { group: 'high_confidence', entries: [] }, null, null), { action: 'accept', body: {} });
  assert.match(confirmPlan({ kind: 'change_list' }, { points: [{ state: 'accepted' }, { state: 'pending' }] }).error, /还有 1 条/);
  assert.deepEqual(confirmPlan({ kind: 'change_list' }, { points: [{ state: 'accepted' }] }), { action: 'execute', body: {} });
  assert.match(confirmPlan({ kind: 'suspension' }, { options: [] }, null, null).error, /上传文本版/);
  assert.equal(confirmPlan({ kind: 'stale' }, {}).action, 'refresh');
  assert.equal(confirmPlan({ kind: 'resumable' }, {}).action, 'resume');
  assert.equal(confirmPlan({ kind: 'notification', actions: ['dismiss'] }, {}).action, 'dismiss');
});

test('出处短标签、汇总条副标题、今天的进度、变更点文字、类型样式', () => {
  assert.equal(anchorLabel('file:resource/others/02-门店补货规则.docx#p:9.2'), '§9.2');
  assert.equal(anchorLabel('file:resource/schema/06-商品品类表.xlsx#cell:品类表!D12'), '品类表 D12');
  assert.equal(summarySub({ started_at: at(1, 15, 10), ended_at: at(1, 17, 2), state: 'completed', cost: { amount: 86, currency: 'CNY' } }), '15:10 – 17:02 · 全部完成');
  assert.equal(summarySub({ started_at: at(1, 15, 10), ended_at: null, state: 'running', cost: null }), '15:10 开始 · 运行中');
  // 只列有剩余的几类，每类只给剩余数
  assert.deepEqual(todayRows({ remaining_by_filter: { decision: 2, autobuild_review: 8, stale: 0 } }), [['决策', '2 剩余'], ['自主构建复核', '8 剩余']]);
  assert.equal(changePointText({ condition: '乳制品陈列上限', value: '120 → 150 箱', scope: '' }), '乳制品陈列上限 120 → 150 箱');
  assert.equal(changePointText({ condition: 'x', rewritten_text: '改写后' }), '改写后');
  assert.equal(impactName({ kind: 'rule', name: 'R-11 临时加量须审批' }), 'R-11');
  assert.equal(impactName({ type: 'trace.scenario', title: '场景 6' }), '场景 6');
  assert.deepEqual(kindStyle('check_findings'), ['conflict', 'alert']);
  assert.deepEqual(kindStyle('format_migration'), ['resume', 'inbox']);
});

test('mock 待处理：主示例项目 15 项，筛选计数与设计稿一致；运行中只有已经发生的复核', () => {
  const count = (store) => {
    const { head, tail, run } = mainItems(store);
    const all = [...head, ...run(), ...tail].map(([it]) => it);
    const by = (fn) => all.filter(fn).length;
    return {
      all: all.length,
      autobuild_review: by((it) => (it.kind === 'review' && it.source === 'autobuild') || it.kind === 'suspension'),
      decision: by((it) => it.kind === 'decision'),
      change_list: by((it) => it.kind === 'change_list'),
      stale: by((it) => it.kind === 'stale'),
      resumable: by((it) => it.kind === 'resumable'),
    };
  };
  assert.deepEqual(count(createRunStore('completed')), { all: 15, autobuild_review: 8, decision: 2, change_list: 1, stale: 3, resumable: 1 });
  assert.equal(count(createRunStore('running')).all, 13);
  const done = createRunStore('completed');
  const hi = runItems(done).find(([it]) => it.high_confidence);
  assert.equal(hi[0].title, '高置信的 13 个自动决定，可以一起接受');
  done.acceptHigh();
  assert.equal(runItems(done).some(([it]) => it.high_confidence), false);
});

test('人工节点的决策卡：没有自定义回答，不提示 E、E 不进改写、只能按选项回答', () => {
  const [it, q] = humanNodeItem();
  assert.equal(it.kind, 'decision');
  assert.equal(it.source, 'plugin');
  assert.equal(q.options.some((o) => o.custom), false);
  // 底栏只提示 1–4 选择，不提示 E
  assert.deepEqual(keyHints(q.options), { rewrite: false });
  assert.equal(pickHint(q.options), '先选一个选项');
  assert.deepEqual(confirmPlan(it, q, null, null), { error: '先选一个选项' });
  assert.deepEqual(confirmPlan(it, q, 1, null), { action: 'answer', body: { option_id: 'B' } });
  // 普通决策卡有「其他，我来说」时照常提示 E
  const withCustom = [{ id: 'A' }, { id: 'D', custom: true }];
  assert.deepEqual(keyHints(withCustom), { rewrite: true });
  assert.match(pickHint(withCustom), /按 E 写下你的方向/);
  // 没有选项的事项（过期、续跑、变更清单）不出键位提示
  assert.equal(keyHints([]), null);
});

test('底栏主按钮按类型写清楚会做什么', () => {
  assert.equal(confirmLabel({ kind: 'decision' }, {}), '确认并下一条');
  assert.equal(confirmLabel({ kind: 'review' }, { group: 'high_confidence' }), '全部接受并下一条');
  assert.equal(confirmLabel({ kind: 'change_list' }, {}), '执行清单并下一条');
  assert.equal(confirmLabel({ kind: 'stale' }, {}), '刷新并下一条');
  assert.equal(confirmLabel({ kind: 'resumable' }, {}), '续跑并下一条');
  assert.equal(confirmLabel({ kind: 'notification', actions: ['dismiss'] }, {}), '忽略并下一条');
  // 和「确认并下一条」实际发的动作一致
  assert.equal(confirmPlan({ kind: 'stale' }, {}).action, 'refresh');
  assert.equal(confirmPlan({ kind: 'notification', actions: ['dismiss'] }, {}).action, 'dismiss');
});

test('mock IN-01：没有证据冲突这一类，filter=evidence_conflict 回 400；计数的分类和筛选带一致', () => {
  const routes = [];
  registerInbox({
    on: (method, pattern, handler) => routes.push({ method, re: new RegExp(`^/api/v1${pattern}$`), handler }),
    json: (status, body) => ({ status, body }),
    err: (status, code, message, details) => ({ status, body: { code, message, details } }),
    db: {}, F, sc: {}, uid: () => '1', cardOf: () => null, convsOf: () => [], emitProj: () => {}, emitUser: () => {}, emitConv: () => {},
  });
  const get = (query) => {
    const u = new URL(`http://localhost/api/v1/projects/${F.MAIN_PID}/inbox${query}`);
    const r = routes.find((x) => x.method === 'GET' && x.re.test(u.pathname));
    return r.handler({ m: u.pathname.match(r.re), query: u.searchParams });
  };
  assert.deepEqual([get('?filter=evidence_conflict').status, get('?filter=evidence_conflict').body.code], [400, 'invalid_argument']);
  const all = get('');
  assert.equal(all.status, 200);
  assert.deepEqual(Object.keys(all.body.counts.by_filter), FILTERS.map(([k]) => k));
  assert.equal(all.body.items.some((it) => it.kind === 'evidence_conflict'), false);
});
