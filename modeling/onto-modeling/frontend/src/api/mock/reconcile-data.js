// mock · 数据表对照（schema free 模式第二批）：主示例项目的对照结果、流程提示与发布检查的缺数据小结，全部合成。
// 格式同设计稿 schema-modes.md 附录「第二批共用契约」。
const it = (category, reason, kind, o) => {
  const id = o.id || {
    table: `table:${o.table}`, column: `column:${o.table}.${o.column}`, object: `object:${o.object}`, attribute: `attribute:${o.object}.${o.attribute}`,
  }[kind];
  return {
    id, kind, category, reason, table: null, column: null, object: null, attribute: null,
    label: o.column || o.attribute || o.object || o.table || '', evidence: '', candidates: [], decision: null, ...o,
  };
};
const bound = (kind, o) => it('bound', null, kind, o);
// label：人读的名字（属性的中文名称、对象名、列或表的注释）；属性另带 object_label（所属对象名）
const LABELS = {
  'table:erp.replenish_order': '补货单表', 'column:erp.replenish_order.order_no': '补货单号', 'column:erp.replenish_order.store_code': '门店编码',
  'table:erp.store': '门店表', 'column:erp.store.store_code': '门店编码', 'table:erp.goods_category': '商品品类表',
  'column:erp.store.region_manager': '区域经理', 'column:erp.replenish_order.urgent_flag': '加急标记', 'table:erp.promo_plan': '促销计划表',
  'column:erp.replenish_order.created_at': '创建时间', 'column:erp.replenish_order.updated_by': '修改人', 'column:erp.store.legacy_code': '旧编码',
  'attribute:补货单.is_overdue': '是否逾期', 'attribute:门店.avg_daily_sales': '日均销量', 'object:门店特殊需求': '门店特殊需求',
  'attribute:门店特殊需求.request_qty': '申请加量', 'attribute:补货单.approver': '审批人',
  'column:erp.replenish_order.qty': '数量', 'table:erp.replenish_std': '补货标准表',
};

export function reconcileResult() {
  const items = [
    bound('table', { table: 'erp.replenish_order', object: '补货单' }),
    bound('column', { table: 'erp.replenish_order', column: 'order_no', object: '补货单', attribute: 'order_no' }),
    bound('column', { table: 'erp.replenish_order', column: 'store_code', object: '补货单', attribute: 'store_code' }),
    bound('table', { table: 'erp.store', object: '门店' }),
    bound('column', { table: 'erp.store', column: 'store_code', object: '门店', attribute: 'store_code' }),
    bound('table', { table: 'erp.goods_category', object: '商品品类' }),
    it('table_extra', 'pending', 'column', {
      table: 'erp.store', column: 'region_manager', evidence: '02-门店补货规则 提到超量由区域审批',
      candidates: [{ object: '门店', attribute: 'region_approver', score: 0.6 }],
    }),
    it('table_extra', 'pending', 'column', { table: 'erp.replenish_order', column: 'urgent_flag', evidence: '样例补货单里没有加急字段' }),
    it('table_extra', 'suggest_add', 'table', { table: 'erp.promo_plan', evidence: '09-修订通知 提到促销期间配额上浮' }),
    it('table_extra', 'technical', 'column', { table: 'erp.replenish_order', column: 'created_at' }),
    it('table_extra', 'technical', 'column', {
      table: 'erp.replenish_order', column: 'updated_by', decision: { value: 'technical', fingerprint: 'f-updated-by', by: 'user' },
    }),
    it('table_extra', 'ignored', 'column', {
      table: 'erp.store', column: 'legacy_code', decision: { value: 'ignored', fingerprint: 'f-legacy-code', by: 'user' },
    }),
    it('ontology_extra', 'extension', 'attribute', { object: '补货单', attribute: 'is_overdue' }),
    it('ontology_extra', 'missing_data', 'attribute', { object: '门店', attribute: 'avg_daily_sales', evidence: '02-门店补货规则：日均销量 ≥80 箱时配额上限 150 箱' }),
    it('ontology_extra', 'missing_data', 'object', { object: '门店特殊需求', evidence: '07-门店C特殊需求.pdf' }),
    it('ontology_extra', 'missing_data', 'attribute', { object: '门店特殊需求', attribute: 'request_qty', evidence: '07-门店C特殊需求.pdf：临时加量 30 箱' }),
    it('ontology_extra', 'missing_data', 'attribute', { id: 'mention:陈列上限', object: '陈列量标准', attribute: null, label: '陈列上限', evidence: '04-商品陈列说明：每类陈列上限' }),
    it('ontology_extra', 'elsewhere', 'attribute', {
      object: '补货单', attribute: 'approver', evidence: '补货单表里没有审批人',
      candidates: [{ table: 'erp.replenish_ledger', column: 'approver', score: 0.7 }],
    }),
    it('mismatch', 'type', 'column', { table: 'erp.replenish_order', column: 'qty', object: '补货单', attribute: 'qty', evidence: '表里是文本，本体是整数' }),
    it('mismatch', 'shared_table', 'table', { table: 'erp.replenish_std', object: '安全库存标准', evidence: '一张表里同时有安全库存标准和陈列量标准' }),
  ];
  items.forEach((x) => {
    if (LABELS[x.id]) x.label = LABELS[x.id];
    if (x.kind === 'attribute') x.object_label = x.object;
  });
  return { version: 1, mode: 'free', fingerprint: 'mock-fp-1', counts: countsOf(items), items };
}

export function countsOf(items) {
  const n = (f) => items.filter(f).length;
  return {
    bound: n((x) => x.category === 'bound'),
    table_extra: n((x) => x.category === 'table_extra'),
    ontology_extra: n((x) => x.category === 'ontology_extra'),
    mismatch: n((x) => x.category === 'mismatch'),
    missing_data: n((x) => x.reason === 'missing_data'),
    pending: n((x) => x.reason === 'pending'),
  };
}

// 用户决定（POST decisions）：ignored 改成「不需要」；technical 记下确认；null 撤销回原来的原因
export function applyDecisions(result, decisions, original) {
  const items = result.items.map((x) => {
    const d = decisions.find((y) => y.id === x.id);
    if (!d) return x;
    if (d.value == null) {
      const was = original.items.find((y) => y.id === x.id);
      const reason = was && was.reason !== 'ignored' ? was.reason : 'pending';
      return { ...x, reason, decision: null };
    }
    const decision = { value: d.value, fingerprint: `f-${x.id}`, by: 'user' };
    return { ...x, reason: d.value === 'ignored' ? 'ignored' : x.reason, decision };
  });
  return { ...result, counts: countsOf(items), items };
}

// 流程提示（契约「提示」一节）
export const reconcilePendingNotice = (n) => ({
  kind: 'reconcile_pending', count: n, text: `${n} 项待判断`,
  actions: [{ label: '处理', type: 'dialog', dialog: 'schema_reconcile' }],
});
export const reconcileMismatchNotice = (n) => ({
  kind: 'reconcile_mismatch', count: n, text: `${n} 项对不上`,
  actions: [{ label: '查看', type: 'dialog', dialog: 'schema_reconcile', tab: 'mismatch' }],
});
export const missingDataNotice = (n) => ({
  kind: 'missing_data', count: n, text: `缺 ${n} 项数据`,
  actions: [
    { label: '查看', type: 'dialog', dialog: 'missing_data' },
    { label: '导出清单', type: 'export', export: 'missing_data' },
    { label: '去发布', type: 'navigate', page: 'publish' },
  ],
});

// 发布检查数据绑定一项的 missing_data
export function publishMissingData(result) {
  const items = result.items.filter((x) => x.reason === 'missing_data');
  return { count: items.length, items };
}
