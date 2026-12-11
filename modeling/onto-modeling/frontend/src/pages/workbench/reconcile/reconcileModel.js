// 数据表对照（schema free 模式第二批）：对照结果 reports/schema-reconcile.json 的界面整理。
// 格式见设计稿 schema-modes.md 附录「第二批共用契约」：items 每项 kind、category、reason、表列与对象属性两边、证据、候选、用户决定。
// 对照弹窗按四类分页；缺数据弹窗按对象分组；导出清单、发布页小结都从同一份 reason = missing_data 的项来。

export const TABS = [
  ['bound', '已绑定'], ['table_extra', '表里多出'], ['ontology_extra', '本体多出'], ['mismatch', '对不上'],
];

// 原因标签：[文字, 色调]
export const REASONS = {
  technical: ['技术字段', 'gray'],
  suggest_add: ['建议补进本体', 'blue'],
  pending: ['待判断', 'amber'],
  ignored: ['不需要', 'gray'],
  extension: ['扩展', 'teal'],
  missing_data: ['缺数据', 'amber'],
  elsewhere: ['可能在别处', 'blue'],
  type: ['类型不符', 'red'],
  value: ['取值不符', 'red'],
  multi_table: ['跨表', 'amber'],
  shared_table: ['一表多对象', 'amber'],
  primary_key: ['主键不一致', 'red'],
};
export const reasonTag = (item) => {
  const r = REASONS[item?.reason];
  return r ? { text: r[0], tone: r[1] } : null;
};

const itemsOf = (result) => result?.items || [];

// 四个标签页的数字：接口的 counts 优先，没有就按 items 数
export function reconcileTabs(result) {
  const items = itemsOf(result);
  return TABS.map(([id, title]) => ({
    id, title, count: result?.counts?.[id] ?? items.filter((x) => x.category === id).length,
  }));
}

// 默认打开有待判断项的那一页；没有待判断时打开第一个有项目的问题页，都没有就是已绑定
export function defaultTab(result) {
  const items = itemsOf(result);
  const pending = items.find((x) => x.reason === 'pending');
  if (pending) return pending.category;
  return ['table_extra', 'ontology_extra', 'mismatch'].find((c) => items.some((x) => x.category === c)) || 'bound';
}

export const tabItems = (result, tab) => itemsOf(result).filter((x) => x.category === tab);

// 一行的两边：表或列 → 对象或属性；只有一边就只显示一边；两边都没有用 label。
// label 是人读的名字（属性的中文名称、对象名、列或表的注释），object_label 是属性所属对象名：
// 本体一侧优先用它们，没有再退回英文名；表一侧照旧显示表名、列名
const tableSide = (x) => (x.table ? (x.column ? `${x.table}.${x.column}` : x.table) : null);
const objName = (x) => (x.kind === 'object' ? x.label || x.object : x.object_label || x.object) || '';
const attrName = (x) => (x.kind === 'attribute' ? x.label || x.attribute : x.attribute) || '';
const ontologySide = (x) => {
  const o = objName(x);
  const a = attrName(x);
  if (a) return o ? `${o}.${a}` : a;
  return o || null;
};
export function itemSides(item) {
  const left = tableSide(item);
  const right = ontologySide(item);
  if (!left && !right) return { left: item.label || item.id, right: null };
  return { left, right };
}

// 一行的按钮：
// - 已有决定（不需要、确认的技术字段）只给「撤销」；
// - 待判断、建议补进本体、可能在别处、对不上：「交给助手」；
// - 表或列的技术字段、待判断、建议补进本体：「不需要」（技术字段这一下是确认技术字段，值为 technical）；
// - 缺数据：「补数据」（跳资料页上传数据表）。
// 结果过期（stale）时按钮都置灰，只留弹窗顶部的「重新对照」
const ASK = new Set(['pending', 'suggest_add', 'elsewhere']);
const DECIDE = new Set(['technical', 'pending', 'suggest_add']);
export function itemActions(item, { stale = false, submission, sessionState = 'idle' } = {}) {
  const out = [];
  if (item.decision?.value || item.reason === 'ignored') out.push({ key: 'undo', label: '撤销', value: null });
  else {
    if (ASK.has(item.reason) || item.category === 'mismatch') out.push({ key: 'ask', label: '交给助手' });
    if (item.reason === 'missing_data') out.push({ key: 'supply', label: '补数据' });
    const tableItem = item.kind === 'table' || item.kind === 'column';
    if (tableItem && DECIDE.has(item.reason)) {
      out.push({ key: 'decide', label: '不需要', value: item.reason === 'technical' ? 'technical' : 'ignored' });
    }
  }
  const waiting = submission === 'active' && !['idle', 'error', 'closed'].includes(sessionState);
  return out.map((a) => ({
    ...a,
    label: a.key === 'ask' && ['submitted', 'active'].includes(submission) ? (waiting ? '已提交给助手' : '继续处理') : a.label,
    disabled: !!stale || submission === 'submitting' || (a.key === 'ask' && waiting),
  }));
}

// 交给助手的消息：哪一项、什么原因、证据和候选、要它做什么；中文名后面带上英文名称，助手好定位
const withKey = (name, key) => (name && key && name !== key ? `${name}（${key}）` : name || key || '');
const sideText = (x) => {
  const left = x.table ? (x.column ? `列 ${x.table}.${x.column}` : `表 ${x.table}`) : null;
  const o = objName(x);
  const a = x.kind === 'attribute' ? withKey(x.label, x.attribute) : x.attribute;
  const right = a ? `属性 ${o ? `${o}.` : ''}${a}` : o ? `对象 ${o}` : null;
  return [left, right].filter(Boolean).join(' → ') || x.label || x.id;
};
const candidateText = (c) => (c.table ? tableSide(c) : ontologySide(c));
const ASK_TAIL = {
  pending: '判断它该对应哪个对象或属性，还是不需要',
  suggest_add: '把它补进本体并绑定',
  elsewhere: '在候选里找到对应的列并绑定',
};
const RECONCILE_PROMPT_PREFIX = '数据表对照 · ';
export function reconcileAsk(item) {
  const tag = reasonTag(item);
  const cands = (item.candidates || []).map(candidateText).filter(Boolean);
  return [
    `${RECONCILE_PROMPT_PREFIX}${tag ? tag.text : '已绑定'}：${sideText(item)}。`,
    item.evidence ? `证据：${item.evidence}。` : '',
    cands.length ? `候选：${cands.join('、')}。` : '',
    `请${ASK_TAIL[item.reason] || '核对两边并修正'}。`,
  ].join('');
}

// 和当前对照项的完整消息匹配，兼容之前发出的消息；证据或候选变了可以重新提交。
export function reconcileSubmissions(conversation, earlier = []) {
  const messages = new Map();
  const deliveries = new Map();
  let completed = conversation.lastTurnEndSeq || 0;
  for (const event of earlier) {
    if (event.type === 'message.user') messages.set(event.data.message_id, { ...event.data, kind: 'user', seq: Number(event.id), ts: event.ts });
    if (event.type === 'message.delivery') deliveries.set(event.data.message_id, event.data.state);
    if (event.type === 'session.state' && ['idle', 'error', 'closed'].includes(event.data.state)) completed = Math.max(completed, Number(event.id) || 0);
  }
  for (const key of conversation.order) {
    const message = conversation.items[key];
    if (message?.kind !== 'user') continue;
    messages.set(message.message_id || key, message);
    if (message.delivery_state) deliveries.set(message.message_id, message.delivery_state.state);
  }
  const submissions = new Map();
  const started = timestamp(conversation.session?.turn_started_at);
  const running = !['idle', 'error', 'closed'].includes(conversation.session?.state || 'idle');
  const latest = [...messages.values()].filter((message) => message.delivery !== 'steer').at(-1);
  for (const message of messages.values()) {
    if (!message.text?.startsWith(RECONCILE_PROMPT_PREFIX)) continue;
    const delivery = conversation.unseenDeliveries?.[message.message_id]?.state || deliveries.get(message.message_id);
    if (delivery === 'returned') continue;
    if (!message.local || message.message_id) {
      // 旧提交只证明曾经发送；只有本轮收到的消息或仍排队的插话才禁用当前行。
      const sent = timestamp(message.ts);
      const pending = message.delivery === 'steer' && (!delivery || delivery === 'pending');
      const currentTurn = message.seq != null && completed > 0 ? message.seq > completed
        : (sent != null && started != null && sent >= started) || message === latest;
      const active = running && (pending || currentTurn);
      submissions.set(message.text, active ? 'active' : 'submitted');
    }
    else submissions.set(message.text, 'submitting');
  }
  return submissions;
}

function timestamp(value) {
  if (value == null) return null;
  const n = typeof value === 'number' ? value * 1000 : Date.parse(value);
  return Number.isFinite(n) ? n : null;
}

// 服务端先筛选提交、撤回与轮次结束，再分页；不逐页拉取助手与工具输出。
export async function earlierReconcileMessages(api, pid, cid, before, active = () => true) {
  const pages = [];
  while (before != null && active()) {
    const page = await api.messages(pid, cid, { limit: 500, before_seq: before, purpose: 'reconcile' });
    if (!active()) return [];
    pages.push((page.items || []).filter((event) => event.type === 'message.delivery' || event.type === 'session.state'
      || (event.type === 'message.user' && event.data?.text?.startsWith(RECONCILE_PROMPT_PREFIX))));
    if (!page.has_more) break;
    if (page.first_seq == null || page.first_seq >= before) throw new Error('无法读取更早的提交记录，请重试');
    before = page.first_seq;
  }
  return pages.reverse().flat();
}

// ---------- 缺数据 ----------
export const missingItems = (result) => itemsOf(result).filter((x) => x.reason === 'missing_data');

// 对象名、属性名（人读的名字优先，没有退回英文名；资料里提到的 mention: 可能只有 label）
export function missingName(item) {
  if (item.kind === 'object') return { object: objName(item), attribute: '' };
  return { object: objName(item), attribute: attrName(item) };
}

// 按对象分组（同一个对象按 object 归到一组，显示用人读的名字）：缺的是整个对象时它记在组上（按钮放组标题那一行），缺的属性列在组里
export function missingGroups(items) {
  const groups = new Map();
  (items || []).forEach((it) => {
    const key = it.object || missingName(it).object;
    const g = groups.get(key) || { object: missingName(it).object, item: null, rows: [] };
    if (it.kind === 'object') { g.item = it; g.object = missingName(it).object; } else g.rows.push(it);
    groups.set(key, g);
  });
  return [...groups.values()];
}

// 缺数据三个去处里交给助手的两个：消息写清楚哪个对象的哪个属性要做什么
export function missingAsk(item, op) {
  const object = missingName(item).object;
  const attribute = item.kind === 'object' ? '' : withKey(item.label, item.attribute);
  if (op === 'derive') {
    return attribute
      ? `把「${object}」的属性「${attribute}」改为派生：加「派生」标签，写明由哪个操作写入。`
      : `把对象「${object}」改为操作产出：写进产生它的操作的「输出」，不放在本体里。`;
  }
  return attribute ? `删掉「${object}」的属性「${attribute}」。` : `删掉对象「${object}」。`;
}

// 导出清单：UTF-8 带 BOM（Excel 直接打开不乱码），列为对象、属性、类型、证据；按分组顺序；
// 以 = + - @ 开头的格子前面加 '，免得表格软件当公式算
const cell = (v) => {
  let s = String(v ?? '');
  if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`;
  return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
};
export const MISSING_CSV_NAME = '缺数据清单.csv';
export function missingCsv(items) {
  const ordered = missingGroups(items).flatMap((g) => [...(g.item ? [g.item] : []), ...g.rows]);
  const rows = [['对象', '属性', '类型', '证据']].concat(ordered.map((it) => {
    const n = missingName(it);
    return [n.object, n.attribute, it.kind === 'object' ? '对象' : '属性', it.evidence || ''];
  }));
  return `﻿${rows.map((r) => r.map(cell).join(',')).join('\r\n')}\r\n`;
}
export function downloadMissingCsv(items) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([missingCsv(items)], { type: 'text/csv;charset=utf-8' }));
  a.download = MISSING_CSV_NAME;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

// 发布页数据绑定一项的缺数据小结（PB-01 数据绑定的 missing_data）：没有就是 null
export function publishMissing(check) {
  const gate = (check?.gates || []).find((g) => g.id === 'data_binding');
  const md = gate?.missing_data || check?.binding?.missing_data;
  const items = md?.items || [];
  const count = md?.count ?? items.length;
  return count > 0 ? { count, items, text: `缺 ${count} 项数据` } : null;
}
