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

// 一行的两边：表或列 → 对象或属性；只有一边就只显示一边；两边都没有（资料里提到的）用 label
const tableSide = (x) => (x.table ? (x.column ? `${x.table}.${x.column}` : x.table) : null);
// 资料里提到的属性（mention:）可能只有 label
const attrOf = (x) => x.attribute || (x.kind === 'attribute' ? x.label : null);
const ontologySide = (x) => (x.object ? (attrOf(x) ? `${x.object}.${attrOf(x)}` : x.object) : null);
export function itemSides(item) {
  const left = tableSide(item);
  const right = ontologySide(item);
  if (!left && !right) return { left: item.label || item.id, right: null };
  return { left, right };
}

// 一行的按钮：
// - 已有决定（不需要、确认的技术字段）只给「撤销」；
// - 待判断、建议补进本体、可能在别处、对不上：「交给助手」；
// - 表或列的技术字段、待判断：「不需要」（技术字段这一下是确认技术字段，值为 technical）；
// - 缺数据：「补数据」（跳资料页上传数据表）
const ASK = new Set(['pending', 'suggest_add', 'elsewhere']);
export function itemActions(item) {
  if (item.decision?.value || item.reason === 'ignored') return [{ key: 'undo', label: '撤销', value: null }];
  const out = [];
  if (ASK.has(item.reason) || item.category === 'mismatch') out.push({ key: 'ask', label: '交给助手' });
  if (item.reason === 'missing_data') out.push({ key: 'supply', label: '补数据' });
  const tableItem = item.kind === 'table' || item.kind === 'column';
  if (tableItem && (item.reason === 'technical' || item.reason === 'pending')) {
    out.push({ key: 'decide', label: '不需要', value: item.reason === 'technical' ? 'technical' : 'ignored' });
  }
  return out;
}

// 交给助手的消息：哪一项、什么原因、证据和候选、要它做什么
const sideText = (x) => {
  const left = x.table ? (x.column ? `列 ${x.table}.${x.column}` : `表 ${x.table}`) : null;
  const right = x.object ? (attrOf(x) ? `属性 ${x.object}.${attrOf(x)}` : `对象 ${x.object}`) : null;
  return [left, right].filter(Boolean).join(' → ') || x.label || x.id;
};
const candidateText = (c) => (c.table ? tableSide(c) : ontologySide(c));
const ASK_TAIL = {
  pending: '判断它该对应哪个对象或属性，还是不需要',
  suggest_add: '把它补进本体并绑定',
  elsewhere: '在候选里找到对应的列并绑定',
};
export function reconcileAsk(item) {
  const tag = reasonTag(item);
  const cands = (item.candidates || []).map(candidateText).filter(Boolean);
  return [
    `数据表对照 · ${tag ? tag.text : '已绑定'}：${sideText(item)}。`,
    item.evidence ? `证据：${item.evidence}。` : '',
    cands.length ? `候选：${cands.join('、')}。` : '',
    `请${ASK_TAIL[item.reason] || '核对两边并修正'}。`,
  ].join('');
}

// ---------- 缺数据 ----------
export const missingItems = (result) => itemsOf(result).filter((x) => x.reason === 'missing_data');

// 对象名、属性名：资料里提到的（mention:）可能只有 label
export function missingName(item) {
  if (item.kind === 'object') return { object: item.object || item.label || '', attribute: '' };
  return { object: item.object || '', attribute: item.attribute || item.label || '' };
}

// 按对象分组：缺的是整个对象时它记在组上（按钮放组标题那一行），缺的属性列在组里
export function missingGroups(items) {
  const groups = new Map();
  (items || []).forEach((it) => {
    const { object } = missingName(it);
    const g = groups.get(object) || { object, item: null, rows: [] };
    if (it.kind === 'object') g.item = it;
    else g.rows.push(it);
    groups.set(object, g);
  });
  return [...groups.values()];
}

// 缺数据三个去处里交给助手的两个：消息写清楚哪个对象的哪个属性要做什么
export function missingAsk(item, op) {
  const { object, attribute } = missingName(item);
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
