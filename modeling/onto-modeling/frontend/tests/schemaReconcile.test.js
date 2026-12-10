// 对象来源第二批前端：流程提示的弹窗 / 导出 / 跳页按钮、数据表对照弹窗（标签页计数、默认页、每行按钮、交给助手的消息）、
// 缺数据弹窗（分组、三个去处的消息）、导出清单 CSV、发布页数据绑定的缺数据小结，以及 mock 的对照接口
import assert from 'node:assert/strict';
import test from 'node:test';
import * as R from '../src/api/mock/reconcile-data.js';
import {
  defaultTab, itemActions, itemSides, missingAsk, missingCsv, missingGroups, missingItems, missingName, publishMissing, reasonTag,
  reconcileAsk, reconcileTabs, tabItems,
} from '../src/pages/workbench/reconcile/reconcileModel.js';
import { mergeFlow, noticeView } from '../src/state/flow.js';

const item = (o) => ({
  id: 'x', kind: 'column', category: 'table_extra', reason: 'pending', table: null, column: null, object: null, attribute: null,
  label: '', evidence: '', candidates: [], decision: null, ...o,
});
const acts = (o, opt) => itemActions(item(o), opt).map((a) => [a.key, a.label, a.value]);

test('流程提示：缺数据操作与独立的知识包发布入口分开展示；待判断是一个弹窗按钮', () => {
  const md = noticeView(R.missingDataNotice(3));
  assert.equal(md.text, '缺 3 项数据');
  assert.deepEqual(md.buttons.map((b) => [b.label, b.kind, b.target, b.icon, b.query, b.primary]), [
    ['查看', 'dialog', 'missing_data', null, null, true],
    ['导出清单', 'export', 'missing_data', 'download', null, false],
  ]);
  assert.deepEqual(md.standaloneButtons.map((b) => [b.label, b.kind, b.action.page]), [['去发布', 'navigate', 'publish']]);
  const rp = noticeView(R.reconcilePendingNotice(2));
  assert.equal(rp.text, '2 项待判断');
  assert.deepEqual(rp.buttons.map((b) => [b.label, b.kind, b.target]), [['处理', 'dialog', 'schema_reconcile']]);
  const mismatch = noticeView(R.reconcileMismatchNotice(2));
  assert.equal(mismatch.text, '2 项对不上');
  assert.deepEqual(mismatch.buttons.map((b) => [b.label, b.kind, b.target, b.tab]), [['查看', 'dialog', 'schema_reconcile', 'mismatch']]);
  // 不认识的动作类型交给建议条那一套
  assert.equal(noticeView({ kind: 'x', text: 't', actions: [{ label: '重试', type: 'retry' }] }).buttons[0].kind, 'action');
});

test('flow.updated：notices_changed 为真时用带来的整份提示替换，否则保留原来的', () => {
  const flow = { flow_hash: 'h1', nodes: [{ id: 'a', state: 'ready' }], slices: [], notices: [R.reconcilePendingNotice(2)] };
  const replaced = mergeFlow(flow, { flow_hash: 'h1', nodes: [], notices_changed: true, notices: [R.missingDataNotice(3)] });
  assert.deepEqual(replaced.notices.map((n) => n.kind), ['missing_data']);
  assert.deepEqual(mergeFlow(flow, { flow_hash: 'h1', nodes: [], notices_changed: true, notices: [] }).notices, []);
  assert.equal(mergeFlow(flow, { flow_hash: 'h1', nodes: [], notices_changed: false }).notices, flow.notices);
  assert.equal(mergeFlow(flow, { flow_hash: 'h1', nodes: [{ id: 'a', state: 'running' }] }).notices, flow.notices);
});

test('对照弹窗：四个标签页的数字按 counts，没有 counts 时按 items 数', () => {
  const r = R.reconcileResult();
  assert.deepEqual(reconcileTabs(r).map((t) => [t.id, t.title, t.count]), [
    ['bound', '已绑定', 6], ['table_extra', '表里多出', 6], ['ontology_extra', '本体多出', 6], ['mismatch', '对不上', 2],
  ]);
  const noCounts = { items: [item({ category: 'mismatch', reason: 'type' })] };
  assert.deepEqual(reconcileTabs(noCounts).map((t) => t.count), [0, 0, 0, 1]);
  assert.deepEqual(reconcileTabs(null).map((t) => t.count), [0, 0, 0, 0]);
  assert.equal(tabItems(r, 'mismatch').length, 2);
});

test('对照弹窗：默认打开有待判断项的那一页；没有待判断打开第一个有项目的问题页；都没有是已绑定', () => {
  assert.equal(defaultTab(R.reconcileResult()), 'table_extra');
  assert.equal(defaultTab({ items: [item({ category: 'ontology_extra', reason: 'pending', kind: 'attribute' })] }), 'ontology_extra');
  assert.equal(defaultTab({ items: [item({ category: 'mismatch', reason: 'type' }), item({ category: 'ontology_extra', reason: 'extension' })] }), 'ontology_extra');
  assert.equal(defaultTab({ items: [item({ category: 'bound', reason: null })] }), 'bound');
  assert.equal(defaultTab(null), 'bound');
});

test('对照弹窗：每行按钮按原因与决定给', () => {
  assert.deepEqual(acts({ reason: 'pending' }), [['ask', '交给助手', undefined], ['decide', '不需要', 'ignored']]);
  assert.deepEqual(acts({ reason: 'pending', kind: 'table' }), [['ask', '交给助手', undefined], ['decide', '不需要', 'ignored']]);
  // 技术字段：「不需要」就是确认技术字段
  assert.deepEqual(acts({ reason: 'technical' }), [['decide', '不需要', 'technical']]);
  assert.deepEqual(acts({ reason: 'technical', decision: { value: 'technical', by: 'user' } }), [['undo', '撤销', null]]);
  assert.deepEqual(acts({ reason: 'ignored', decision: { value: 'ignored', by: 'user' } }), [['undo', '撤销', null]]);
  assert.deepEqual(acts({ reason: 'suggest_add', kind: 'table' }), [['ask', '交给助手', undefined], ['decide', '不需要', 'ignored']]);
  assert.deepEqual(acts({ category: 'ontology_extra', reason: 'elsewhere', kind: 'attribute' }), [['ask', '交给助手', undefined]]);
  assert.deepEqual(acts({ category: 'ontology_extra', reason: 'missing_data', kind: 'attribute' }), [['supply', '补数据', undefined]]);
  assert.deepEqual(acts({ category: 'ontology_extra', reason: 'extension', kind: 'attribute' }), []);
  for (const reason of ['type', 'value', 'multi_table', 'shared_table', 'primary_key']) {
    assert.deepEqual(acts({ category: 'mismatch', reason }), [['ask', '交给助手', undefined]], reason);
  }
  assert.deepEqual(acts({ category: 'bound', reason: null }), []);
  // 结果过期：按钮照列，全部置灰
  assert.deepEqual(itemActions(item({ reason: 'pending' }), { stale: true }).map((a) => [a.label, a.disabled]), [['交给助手', true], ['不需要', true]]);
  assert.deepEqual(itemActions(item({ reason: 'pending' })).map((a) => a.disabled), [false, false]);
  assert.equal(itemActions(item({ reason: 'ignored', decision: { value: 'ignored' } }), { stale: true })[0].disabled, true);
  assert.equal(reasonTag(item({ reason: 'primary_key' })).text, '主键不一致');
  assert.equal(reasonTag(item({ reason: null })), null);
});

test('对照弹窗：一行两边是表或列 → 对象或属性，只有一边只显示一边，都没有用 label', () => {
  assert.deepEqual(itemSides(item({ table: 'orders', column: 'amount', object: '订单', attribute: 'amount' })), { left: 'orders.amount', right: '订单.amount' });
  assert.deepEqual(itemSides(item({ table: 'orders' })), { left: 'orders', right: null });
  assert.deepEqual(itemSides(item({ object: '订单', attribute: 'is_overdue' })), { left: null, right: '订单.is_overdue' });
  assert.deepEqual(itemSides(item({ id: 'mention:陈列上限', label: '陈列上限' })), { left: '陈列上限', right: null });
  // 本体一侧优先用 label（属性中文名、对象名）和 object_label（所属对象名），没有退回英文名；表一侧照旧
  assert.deepEqual(itemSides(item({ kind: 'attribute', category: 'ontology_extra', object: 'store', object_label: '门店', attribute: 'avg_daily_sales', label: '日均销量' })), { left: null, right: '门店.日均销量' });
  assert.deepEqual(itemSides(item({ kind: 'object', category: 'ontology_extra', object: 'store_request', label: '门店特殊需求' })), { left: null, right: '门店特殊需求' });
  assert.deepEqual(itemSides(item({ table: 'erp.store', column: 'region_manager', label: '区域经理' })), { left: 'erp.store.region_manager', right: null });
  assert.deepEqual(itemSides(item({ table: 't', column: 'qty', object: 'order', object_label: '补货单', attribute: 'qty', label: '数量' })), { left: 't.qty', right: '补货单.qty' });
  // 资料里提到的属性只有 label：接在对象后面
  assert.deepEqual(itemSides(item({ id: 'mention:陈列上限', kind: 'attribute', object: '陈列量标准', label: '陈列上限' })), { left: null, right: '陈列量标准.陈列上限' });
});

test('交给助手：消息写明哪一项、原因、证据、候选和要做的事', () => {
  const pending = item({ table: 'erp.store', column: 'region_manager', evidence: '规则提到区域审批', candidates: [{ object: '门店', attribute: 'region_approver', score: 0.6 }] });
  assert.equal(reconcileAsk(pending), '数据表对照 · 待判断：列 erp.store.region_manager。证据：规则提到区域审批。候选：门店.region_approver。请判断它该对应哪个对象或属性，还是不需要。');
  const elsewhere = item({ kind: 'attribute', category: 'ontology_extra', reason: 'elsewhere', object: '补货单', attribute: 'approver', candidates: [{ table: 'erp.ledger', column: 'approver' }] });
  assert.equal(reconcileAsk(elsewhere), '数据表对照 · 可能在别处：属性 补货单.approver。候选：erp.ledger.approver。请在候选里找到对应的列并绑定。');
  const mismatch = item({ category: 'mismatch', reason: 'type', table: 't', column: 'qty', object: '单', attribute: 'qty' });
  assert.equal(reconcileAsk(mismatch), '数据表对照 · 类型不符：列 t.qty → 属性 单.qty。请核对两边并修正。');
  assert.match(reconcileAsk(item({ kind: 'table', reason: 'suggest_add', table: 'erp.promo' })), /表 erp\.promo。请把它补进本体并绑定。$/);
  // 有中文名时写中文名，后面带英文名称
  const labeled = item({ kind: 'attribute', category: 'ontology_extra', reason: 'elsewhere', object: 'order', object_label: '补货单', attribute: 'approver', label: '审批人' });
  assert.match(reconcileAsk(labeled), /：属性 补货单\.审批人（approver）。/);
});

test('缺数据弹窗：按对象分组，缺整个对象记在组上，资料里提到的属性用 label', () => {
  const items = missingItems(R.reconcileResult());
  assert.equal(items.length, 4);
  const groups = missingGroups(items);
  assert.deepEqual(groups.map((g) => [g.object, g.item?.id || null, g.rows.map((x) => x.id)]), [
    ['门店', null, ['attribute:门店.avg_daily_sales']],
    ['门店特殊需求', 'object:门店特殊需求', ['attribute:门店特殊需求.request_qty']],
    ['陈列量标准', null, ['mention:陈列上限']],
  ]);
  assert.deepEqual(missingGroups([]), []);
  // 分组按 object 归并，显示人读的名字；属性行用中文名称
  const named = missingGroups([
    item({ id: 'attribute:sr.qty', kind: 'attribute', object: 'sr', object_label: '门店特殊需求', attribute: 'qty', label: '申请加量' }),
    item({ id: 'object:sr', kind: 'object', object: 'sr', label: '门店特殊需求' }),
  ]);
  assert.deepEqual(named.map((g) => [g.object, g.item?.id, g.rows.map((x) => missingName(x).attribute)]), [['门店特殊需求', 'object:sr', ['申请加量']]]);
});

test('缺数据弹窗：改为派生、删掉交给助手，消息写清楚哪个对象的哪个属性', () => {
  const attr = item({ kind: 'attribute', object: '门店', attribute: 'avg_daily_sales' });
  const obj = item({ kind: 'object', object: '门店特殊需求' });
  const mention = item({ kind: 'attribute', object: '陈列量标准', label: '陈列上限' });
  assert.equal(missingAsk(attr, 'derive'), '把「门店」的属性「avg_daily_sales」改为派生：加「派生」标签，写明由哪个操作写入。');
  assert.equal(missingAsk(obj, 'derive'), '把对象「门店特殊需求」改为操作产出：写进产生它的操作的「输出」，不放在本体里。');
  assert.equal(missingAsk(attr, 'drop'), '删掉「门店」的属性「avg_daily_sales」。');
  assert.equal(missingAsk(obj, 'drop'), '删掉对象「门店特殊需求」。');
  assert.equal(missingAsk(mention, 'drop'), '删掉「陈列量标准」的属性「陈列上限」。');
  const labeled = item({ kind: 'attribute', object: 'store', object_label: '门店', attribute: 'avg_daily_sales', label: '日均销量' });
  assert.equal(missingAsk(labeled, 'derive'), '把「门店」的属性「日均销量（avg_daily_sales）」改为派生：加「派生」标签，写明由哪个操作写入。');
});

test('导出清单：UTF-8 BOM、四列、按分组顺序；逗号引号要转义，公式开头加单引号', () => {
  const csv = missingCsv(missingItems(R.reconcileResult()));
  assert.ok(csv.startsWith('﻿对象,属性,类型,证据\r\n'));
  const lines = csv.slice(1).trimEnd().split('\r\n');
  assert.equal(lines.length, 5);
  assert.equal(lines[1], '门店,日均销量,属性,02-门店补货规则：日均销量 ≥80 箱时配额上限 150 箱');
  assert.equal(lines[3], '门店特殊需求,申请加量,属性,07-门店C特殊需求.pdf：临时加量 30 箱');
  assert.equal(lines[2], '门店特殊需求,,对象,07-门店C特殊需求.pdf');
  assert.equal(lines[4], '陈列量标准,陈列上限,属性,04-商品陈列说明：每类陈列上限');
  const tricky = missingCsv([item({ kind: 'attribute', object: '甲,乙', attribute: 'a"b', evidence: '=1+1' })]);
  assert.equal(tricky.slice(1).split('\r\n')[1], '"甲,乙","a""b",属性,\'=1+1');
  assert.equal(missingCsv([]), '﻿对象,属性,类型,证据\r\n');
});

test('发布页小结：读数据绑定一项的 missing_data（没有时读 binding），没有缺数据不显示', () => {
  const items = missingItems(R.reconcileResult());
  const onGate = { gates: [{ id: 'data_binding', status: 'pass', missing_data: { count: 4, items } }], binding: {} };
  assert.deepEqual(publishMissing(onGate), { count: 4, items, text: '缺 4 项数据' });
  assert.equal(publishMissing({ gates: [{ id: 'data_binding' }], binding: { missing_data: { count: 2, items: [] } } }).text, '缺 2 项数据');
  assert.equal(publishMissing({ gates: [{ id: 'data_binding', missing_data: { count: 0, items: [] } }] }), null);
  assert.equal(publishMissing({ gates: [] }), null);
  assert.equal(publishMissing(null), null);
});

test('mock：对照提示包含待判断、对不上和缺数据；不需要、撤销改待判断数；发布检查带缺数据清单', async () => {
  globalThis.window = { location: { search: '?mock=reconcile,missing' }, localStorage: { getItem: () => null } };
  const { createMockServer } = await import('../src/api/mock/index.js');
  const F = await import('../src/api/mock/fixtures.js');
  const mock = createMockServer();
  delete globalThis.window;
  const call = async (method, path, body) => (await mock.fetch(`/api/v1${path}`, {
    method, headers: { Authorization: 'Bearer mock.zhangsan.1' }, body: body ? JSON.stringify(body) : undefined,
  })).json();
  const P = `/projects/${F.MAIN_PID}`;
  const flow = await call('GET', `${P}/flow`);
  assert.deepEqual(flow.notices.map((n) => [n.kind, n.text]), [
    ['reconcile_pending', '2 项待判断'], ['reconcile_mismatch', '2 项对不上'], ['missing_data', '缺 4 项数据'],
  ]);
  assert.ok(flow.nodes.some((n) => n.id === 'core.reconcile'));
  const got = await call('GET', `${P}/schema-reconcile`);
  assert.equal(got.available, true);
  assert.equal(got.stale, false);
  assert.equal(got.result.counts.pending, 2);
  const after = await call('POST', `${P}/schema-reconcile/decisions`, { items: [{ id: 'column:erp.store.region_manager', value: 'ignored' }] });
  const row = after.result.items.find((x) => x.id === 'column:erp.store.region_manager');
  assert.equal(row.reason, 'ignored');
  assert.equal(row.decision.value, 'ignored');
  assert.equal(after.result.counts.pending, 1);
  assert.equal((await call('GET', `${P}/flow`)).notices.find((n) => n.kind === 'reconcile_pending').text, '1 项待判断');
  const undone = await call('POST', `${P}/schema-reconcile/decisions`, { items: [{ id: 'column:erp.store.region_manager', value: null }] });
  assert.equal(undone.result.items.find((x) => x.id === 'column:erp.store.region_manager').reason, 'pending');
  assert.equal(undone.result.counts.pending, 2);
  const check = await call('GET', `${P}/publish/check`);
  assert.equal(publishMissing(check).text, '缺 4 项数据');
});

test('更新对照结果后，原来置灰的待判断项可以继续处理', async () => {
  const { createMockServer } = await import('../src/api/mock/index.js');
  const { MAIN_PID } = await import('../src/api/mock/fixtures.js');
  const previous = globalThis.window;
  globalThis.window = { location: { search: '?mock=reconcile:stale' }, localStorage: { getItem: () => null } };
  let mock;
  try { mock = createMockServer(); } finally { globalThis.window = previous; }
  const url = `/api/v1/projects/${MAIN_PID}/schema-reconcile`;
  const call = (path, method, body) => mock.fetch(`${url}${path}`, {
    method, headers: { Authorization: 'Bearer mock.local.1' }, body: body && JSON.stringify(body),
  }).then((res) => res.json());
  const actions = (view) => itemActions(view.result.items.find((row) => row.reason === 'pending'), view);
  const stale = await call('', 'GET');
  assert.ok(actions(stale).every((a) => a.disabled));
  const fresh = await call('/refresh', 'POST');
  assert.deepEqual(actions(fresh).map((a) => [a.label, a.disabled]), [['交给助手', false], ['不需要', false]]);
  const id = fresh.result.items.find((row) => row.reason === 'pending').id;
  const updated = await call('/decisions', 'POST', { items: [{ id, value: 'ignored' }] });
  assert.equal(updated.result.counts.pending, fresh.result.counts.pending - 1);
});
