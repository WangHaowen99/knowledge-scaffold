// Synthetic demo data for ?mock=1: the "换热站运维" example of the design.
// Everything here is made up (names, tables, numbers); hosts use example.com.

import type { EntryType } from '../api/types.ts';

export const NOW = '2026-11-30T10:20:00+08:00';
export const PID = 'pkg_hs0000000001';
export const PKG_NAME = '换热站运维本体';
export const ME = { id: 'operator_a', name: 'operator_a' };
export const RUN_DB = 'con_rundb000001';

export type Attr = [key: string, type: string, unit: string];
export type ObjectDef = { name: string; summary: string; aliases: string[]; attrs: Attr[] };

export const OBJECT_NAMES = ['换热站', '一次网', '二次网', '板式换热器', '补水泵', '补水箱', '定压点', '循环泵', '调度中心', '运行班组',
  '热源厂', '软化水设备', '分段阀', '温度传感器', '压力表', '流量计', '片区', '用户'];

const GENERIC_ATTRS: Attr[] = [['名称', '文本', ''], ['编号', '文本', ''], ['位置', '文本', ''], ['状态', '枚举', '']];

const OBJECTS: Record<string, Omit<ObjectDef, 'name'>> = {
  补水泵: {
    summary: '热源厂定压补水系统的水泵，按定压点压力自动启停，向一次网补充软化水。', aliases: ['补水装置', '定压补水泵'],
    attrs: [['泵编号', '文本', ''], ['型号', '文本', ''], ['额定流量', '数值', 'm³/h'], ['运行状态', '枚举', ''], ['运行频率', '数值', 'Hz'], ['小时补水量', '数值', 'm³/h']],
  },
  一次网: { summary: '从热源厂到各换热站的高温供水管网。', aliases: ['高温网'], attrs: [['循环水量', '数值', 'm³/h'], ['供水温度', '数值', '℃'], ['回水温度', '数值', '℃']] },
  换热站: { summary: '把一次网的热量交换给二次网的站点。', aliases: ['热力站'], attrs: [['站号', '文本', ''], ['站名', '文本', ''], ['片区', '文本', '']] },
  补水箱: { summary: '储存软化水、供补水泵取水的水箱。', aliases: [], attrs: [['容积', '数值', 'm³'], ['液位', '数值', '%']] },
  定压点: { summary: '一次网上维持压力的监测点。', aliases: [], attrs: [['设定压力', '数值', 'MPa'], ['实测压力', '数值', 'MPa']] },
  调度中心: { summary: '统一调度各换热站运行的值班中心。', aliases: [], attrs: [['名称', '文本', ''], ['值班电话', '文本', '']] },
  运行班组: { summary: '负责片区换热站日常值守和巡检的班组。', aliases: [], attrs: GENERIC_ATTRS.slice(0, 3) },
};

export function objectDef(name: string): ObjectDef {
  const known = OBJECTS[name];
  if (known) return { name, ...known };
  const n = 2 + (Array.from(name).length % 3);
  return { name, summary: `${name}，换热站运维中的一类设备或设施。`, aliases: [], attrs: GENERIC_ATTRS.slice(0, n) };
}

// [source, label, target]
export const RELATIONS: [string, string, string][] = [
  ['补水泵', '补水', '一次网'], ['补水箱', '供水', '补水泵'], ['补水泵', '归属', '换热站'], ['一次网', '供热', '换热站'], ['定压点', '监测', '一次网'],
  ['热源厂', '供出', '一次网'], ['分段阀', '隔离', '一次网'], ['流量计', '计量', '一次网'], ['换热站', '包含', '板式换热器'], ['板式换热器', '加热', '二次网'],
  ['软化水设备', '补给', '补水箱'], ['运行班组', '值守', '换热站'], ['调度中心', '调度', '运行班组'], ['循环泵', '驱动', '二次网'], ['换热站', '属于', '片区'],
  ['二次网', '供暖', '用户'], ['压力表', '测量', '定压点'], ['温度传感器', '测量', '二次网'],
];

export type EntryDef = { type: Exclude<EntryType, 'object'>; title: string; summary: string; uses: string[]; file?: string };

export const ENTRIES: EntryDef[] = [
  { type: 'operation', title: '失水率计算', summary: '失水率 = 小时补水量 ÷ 循环水量 × 100%，由脚本 calc_loss_rate.py 计算。', uses: ['补水泵', '一次网'] },
  { type: 'operation', title: '补水量核算', summary: '按补水箱液位变化和补水泵运行时长核算日补水量。', uses: ['补水泵', '补水箱'] },
  { type: 'rule', title: '补水泵启停', summary: '定压点压力低于设定值 0.02 MPa 时启动补水泵，高于 0.03 MPa 时停泵。', uses: ['补水泵', '定压点'] },
  { type: 'operation', title: '管网泄漏处置', summary: '发现一次网泄漏后，按分段关阀、排查、抢修、恢复的顺序处置。', uses: ['一次网', '分段阀'] },
  { type: 'rule', title: '失水率超限上报', summary: '一次网小时失水率超过 1% 时，值班员 15 分钟内报告调度中心。', uses: ['一次网', '调度中心'] },
  { type: 'operation', title: '分段关阀', summary: '按泄漏位置关闭上下游分段阀，缩小停热范围。', uses: ['分段阀'] },
  { type: 'metric', title: '失水率', summary: '小时补水量占循环水量的百分比。', uses: ['一次网'] },
  { type: 'operation', title: '值班交接', summary: '交接班时核对运行参数、未关闭报警和待办事项。', uses: [] },
  { type: 'operation', title: '巡检记录', summary: '按巡检路线记录设备状态和异常。', uses: [] },
  { type: 'operation', title: '换热器清洗', summary: '板式换热器压差超标时安排拆板清洗。', uses: [] },
  { type: 'operation', title: '补水箱补水', summary: '补水箱液位低于下限时启动软化水设备补水。', uses: [] },
  { type: 'operation', title: '定压点调整', summary: '按供热季节调整定压点设定压力。', uses: [] },
  { type: 'operation', title: '循环泵切换', summary: '主备循环泵按周轮换运行。', uses: [] },
  { type: 'operation', title: '二次网调温', summary: '按室外温度曲线调整二次网供水温度。', uses: [] },
  { type: 'rule', title: '定压点低压报警', summary: '定压点压力低于设定值 0.03 MPa 并持续 5 分钟时，发出低压报警。', uses: [] },
  { type: 'rule', title: '补水箱低液位报警', summary: '补水箱液位低于 30% 时报警。', uses: [] },
  { type: 'rule', title: '供水温度上限', summary: '一次网供水温度不得超过 130 ℃。', uses: [] },
  { type: 'rule', title: '回水温度下限', summary: '一次网回水温度不得低于 40 ℃。', uses: [] },
  { type: 'rule', title: '循环泵过载停机', summary: '循环泵电流超过额定值 1.2 倍时停机。', uses: [] },
  { type: 'rule', title: '换热器压差报警', summary: '板式换热器一次侧压差超过 0.1 MPa 时报警。', uses: [] },
  { type: 'rule', title: '分段阀操作许可', summary: '关闭分段阀须经调度中心许可。', uses: [] },
  { type: 'rule', title: '夜间值守要求', summary: '夜间每两小时巡视一次换热站。', uses: [] },
  { type: 'rule', title: '泄漏处置时限', summary: '一次网泄漏须在 4 小时内完成隔离。', uses: [] },
  { type: 'rule', title: '水质超标处置', summary: '补水硬度超标时停用软化水设备并上报。', uses: [] },
  { type: 'rule', title: '设备检修挂牌', summary: '检修设备须挂牌上锁。', uses: [] },
  { type: 'metric', title: '二次网温差', summary: '二次网供回水温差。', uses: [] },
  { type: 'metric', title: '补水量日累计', summary: '一天内的补水量合计。', uses: [] },
  { type: 'metric', title: '换热效率', summary: '二次网得热量与一次网供热量之比。', uses: [] },
  { type: 'metric', title: '单位面积热耗', summary: '单位供热面积的耗热量。', uses: [] },
  { type: 'metric', title: '泵组运行时长', summary: '补水泵和循环泵的累计运行小时数。', uses: [] },
  { type: 'script', title: 'calc_loss_rate', summary: '计算一次网失水率。', uses: ['补水泵', '一次网'], file: 'calc_loss_rate.py' },
  { type: 'script', title: 'makeup_balance', summary: '核算补水量平衡。', uses: ['补水泵', '补水箱'], file: 'makeup_balance.py' },
  { type: 'script', title: 'heat_efficiency', summary: '计算换热效率。', uses: [], file: 'heat_efficiency.py' },
  { type: 'script', title: 'temp_diff', summary: '计算二次网温差。', uses: [], file: 'temp_diff.py' },
  { type: 'script', title: 'pump_runtime', summary: '统计泵组运行时长。', uses: [], file: 'pump_runtime.py' },
  { type: 'script', title: 'daily_makeup', summary: '统计日补水量。', uses: [], file: 'daily_makeup.py' },
  { type: 'script', title: 'area_heat', summary: '计算单位面积热耗。', uses: [], file: 'area_heat.py' },
];

// ---------- provenance ----------
export const KB = { id: 'kb_ops00000001', name: '换热站运维知识库' };
export type Doc = { id: string; title: string; group: 'kb' | 'upload' | 'table'; folder?: string };
export const DOCS: Doc[] = [
  { id: 'doc_01', title: '一次网运行调度规程（2025 修订）.pdf', group: 'kb', folder: '运行规程/一次网' },
  { id: 'doc_02', title: '失水补水管理规定.docx', group: 'kb', folder: '运行规程' },
  { id: 'doc_03', title: '补水泵运行维护手册.pdf', group: 'kb', folder: '设备手册' },
  { id: 'doc_04', title: '管网泄漏处置流程.pdf', group: 'kb', folder: '应急处置' },
  { id: 'doc_05', title: '换热站运维总则.pdf', group: 'kb', folder: '运行规程' },
  { id: 'doc_06', title: '板式换热器检修规程.pdf', group: 'kb', folder: '设备手册' },
  { id: 'doc_07', title: '循环泵操作规程.pdf', group: 'kb', folder: '设备手册' },
  { id: 'doc_08', title: '二次网调节导则.pdf', group: 'kb', folder: '运行规程/二次网' },
  { id: 'doc_09', title: '值班管理制度.docx', group: 'kb', folder: '管理制度' },
  { id: 'doc_10', title: '巡检路线与要点.docx', group: 'kb', folder: '管理制度' },
  { id: 'doc_11', title: '软化水设备说明书.pdf', group: 'kb', folder: '设备手册' },
  { id: 'doc_12', title: '定压补水系统原理.pdf', group: 'kb', folder: '设备手册' },
  { id: 'doc_13', title: '供热季运行方案.docx', group: 'kb', folder: '运行规程' },
  { id: 'doc_14', title: '计量仪表管理办法.docx', group: 'kb', folder: '管理制度' },
  { id: 'doc_15', title: '换热站设备台账说明.xlsx', group: 'kb', folder: '台账' },
  { id: 'doc_16', title: '水质管理规定.pdf', group: 'kb', folder: '运行规程' },
  { id: 'doc_17', title: '热用户服务规范.pdf', group: 'kb', folder: '管理制度' },
  { id: 'doc_18', title: '片区划分说明.docx', group: 'kb', folder: '台账' },
  { id: 'up_01', title: '补水泵铭牌参数.xlsx', group: 'upload' },
  { id: 'up_02', title: '换热站分布表.xlsx', group: 'upload' },
  { id: 'tb_pump_spec', title: 'pump_spec', group: 'table' },
  { id: 'tb_net_flow', title: 'net_flow', group: 'table' },
  { id: 'tb_station_info', title: 'station_info', group: 'table' },
];

export type Cite = { doc: string; page?: number; locator?: string; quote?: string };

const Q_LOSS = '一次网小时失水率超过循环水量的 1% 时，值班员应在 15 分钟内报告调度中心，说明失水量、补水泵运行台数和定压点压力。';

// sources of the entries that matter in the walkthrough; the rest are filled in by `citesFor`
const CITES: Record<string, Cite[]> = {
  'object:补水泵': [{ doc: 'doc_03', page: 3, quote: '补水泵由定压点压力控制启停，额定流量见铭牌。' }, { doc: 'up_01', locator: 'Sheet1!A2:F9' }],
  'object:一次网': [{ doc: 'doc_01', page: 3, quote: '一次网指热源厂至各换热站的高温供回水管网。' }, { doc: 'doc_04', page: 1 }],
  'rule:补水泵启停': [{ doc: 'doc_03', page: 5, quote: '定压点压力低于设定值 0.02 MPa 时自动启动补水泵。' }],
  'rule:失水率超限上报': [{ doc: 'doc_01', page: 12, locator: '4.2 节', quote: Q_LOSS }, { doc: 'doc_02', locator: '第 3 条', quote: '失水率超过 1% 的，当班人员应立即报告调度并记录补水量。' }],
  'rule:定压点低压报警': [{ doc: 'doc_01', page: 14, quote: '定压点压力低于设定值 0.03 MPa 并持续 5 分钟时，发出低压报警。' }],
  'operation:失水率计算': [{ doc: 'doc_01', page: 12, quote: '失水率按小时补水量除以循环水量计算。' }],
  'metric:失水率': [{ doc: 'doc_01', page: 12 }],
};

export const NO_PROVENANCE = ['object:运行班组', 'operation:值班交接', 'metric:二次网温差', 'operation:巡检记录', 'rule:夜间值守要求'];

export const HISTORY: Record<string, { version: string; note: string }[]> = {
  'rule:失水率超限上报': [{ version: '1.1.0', note: '引入，阈值 1.5%' }, { version: '1.3.0', note: '改为 1%' }],
};

export function entryId(type: EntryType, title: string): string {
  return `${type}:${title}`;
}

// deterministic filler sources so the lineage bundles have realistic weights
export function citesFor(id: string, index: number): Cite[] {
  if (NO_PROVENANCE.includes(id)) return [];
  const known = CITES[id];
  if (known) return known;
  const kbDocs = DOCS.filter((d) => d.group === 'kb').slice(4);
  const pick = (k: number) => kbDocs[(index * 3 + k) % kbDocs.length].id;
  const type = id.split(':')[0];
  // objects: 3 or 2 sources; operations 3 or 2; rules and metrics 1
  let n = 1;
  if (type === 'object') n = index % 2 === 0 ? 3 : 2;
  if (type === 'operation') n = index < 4 ? 3 : 2;
  const cites: Cite[] = [];
  for (let k = 0; k < n; k += 1) cites.push({ doc: pick(k), page: 2 + ((index + k) % 9) });
  if (type === 'object' && index % 4 === 1) cites.push({ doc: 'up_02', locator: 'Sheet1' });
  return cites;
}

// ---------- package list ----------
export const COUNTS = { objects: 18, relations: 24, operations: 11, rules: 13, metrics: 6, scripts: 7 };

export const OTHER_PACKAGES = [
  {
    id: 'pkg_cs0000000002', name: '供热客服本体', description: '热用户报修、投诉和回访', status: 'building', current_version: null,
    latest_version: '0.3.0', versions_count: 0, counts: { objects: 9, operations: 4 }, building: { run_id: 'run_cs00000001', progress: { step: 3, of: 6 } },
    extends: null, access: { role: 'builder' },
  },
  {
    id: 'pkg_sp0000000003', name: '安全生产本体', description: '作业许可、隐患排查和事故处置', status: 'published', current_version: '2.0.1',
    latest_version: '2.0.1', versions_count: 5, counts: { objects: 32, operations: 14 }, building: null, extends: null, access: { role: 'asker' },
  },
  {
    id: 'pkg_al0000000004', name: '设备台账本体', description: '设备档案、检修和备件', status: 'draft', current_version: null,
    latest_version: null, versions_count: 0, counts: { objects: 20, operations: 6 }, building: null,
    extends: { package_id: PID, version: '1.3.0' }, access: { role: 'owner' },
  },
] as const;

export const VERSIONS = [
  { version: '1.3.0', parent: '1.2.0', created_at: '2026-11-30T09:40:00+08:00' },
  { version: '1.2.0', parent: '1.1.0', created_at: '2026-11-28T16:10:00+08:00' },
  { version: '1.1.0', parent: '1.0.0', created_at: '2026-11-20T11:30:00+08:00' },
];

export const DIFF = [
  { op: 'add', type: 'operation', key: '管网泄漏处置', title: '管网泄漏处置', summary: '新增操作' },
  { op: 'add', type: 'operation', key: '分段关阀', title: '分段关阀', summary: '新增操作' },
  { op: 'add', type: 'rule', key: '定压点低压报警', title: '定压点低压报警', summary: '新增规则' },
  { op: 'modify', type: 'rule', key: '失水率超限上报', title: '失水率超限上报', summary: '阈值 1.5% → 1%' },
  { op: 'modify', type: 'object', key: '补水泵', title: '补水泵', summary: '别名 + 补水装置' },
] as const;

export const FAILURES = [
  { case_id: 'c07', question: '3 号站昨天的失水率是否超限？', expected: '超限，1.3%', actual: '未超限', verdict: 'fail', reason: '取数时补水量按站号连表，一台泵重复计了 3 次', category: 'data' },
  { case_id: 'c15', question: '定压点低压报警的阈值是多少？', expected: '低于设定值 0.03 MPa 持续 5 分钟', actual: '低于 0.02 MPa', verdict: 'fail', reason: '把补水泵启停条件当成了报警阈值', category: 'knowledge' },
  { case_id: 'c22', question: '谁负责夜间巡视换热站？', expected: '运行班组', actual: '调度中心', verdict: 'fail', reason: '运行班组缺少出处，回答没有用到', category: 'knowledge' },
  { case_id: 'c31', question: '补水泵 P-09 的额定流量是多少？', expected: '60 m³/h', actual: '70 m³/h', verdict: 'fail', reason: '用了最大流量字段', category: 'data' },
] as const;

// ---------- files ----------
export const MD_PUMP = `---
id: makeup-pump
type: object
aliases: [补水装置, 定压补水泵]
---
# 补水泵

热源厂定压补水系统的水泵。按 [[定压点]] 压力自动启停，向 [[一次网]] 补充软化水。

## 属性
| 属性 | 类型 | 单位 | 说明 |
|---|---|---|---|
| 泵编号 | 文本 | — | 站内编号 |
| 运行状态 | 枚举 | — | 运行 / 停止 / 故障 |
| 运行频率 | 数值 | Hz | 变频器输出频率 |
| 小时补水量 | 数值 | m³/h | 每小时补入一次网的水量 |

# 关联对象
- 补水泵 → 补水（泵编号 → 网号）→ [[一次网]]
- [[补水箱]] → 供水 → 补水泵
- 补水泵 → 归属 → [[换热站]]

## 原始资料来源
- 主要参数与启停条件：补水泵运行维护手册.pdf 第 3 页
- 铭牌参数：补水泵铭牌参数.xlsx Sheet1!A2:F9`;

export const MD_NET = `---
id: primary-network
type: object
aliases: [高温网]
---
# 一次网

从 [[热源厂]] 到各 [[换热站]] 的高温供水管网。

## 属性
| 属性 | 类型 | 单位 |
|---|---|---|
| 循环水量 | 数值 | m³/h |
| 供水温度 | 数值 | ℃ |
| 回水温度 | 数值 | ℃ |

## 关系
- [[补水泵]] → 补水 → 一次网
- 一次网 → 供热 → [[换热站]]
- [[分段阀]] → 隔离 → 一次网

## 指标与规则
- [[失水率]]：scripts/calc_loss_rate.py 计算
- [[失水率超限上报]]

## 出处
- 一次网运行调度规程（2025 修订）.pdf 第 3 页`;

export const PY_LOSS = `"""失水率 = 补水量合计 ÷ 循环水量合计 × 100，保留两位。

只做计算：两个合计值由调用方先查好，取同一时段、同一单位（m³）。是否要上报、查漏由规则判断，不在这里。
"""

import argparse
import json
import math
import sys


def fail(code: str, message: str) -> None:
    print("ONTO_PUBLIC_ERROR:" + json.dumps({"code": code, "message": message}, ensure_ascii=False), file=sys.stderr)
    sys.exit(1)


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        head, _, detail = message.partition(": ")
        if head == "the following arguments are required":
            fail("MISSING_ARGUMENT", "缺少参数 " + detail)
        if head.startswith("argument "):
            name = head.removeprefix("argument ")
            fail("INVALID_ARGUMENT", name + (" " + detail if detail.startswith("要") else " 的值不对"))
        fail("INVALID_ARGUMENT", "有不认识的参数")


def number(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError("要是数字")
    return value


def compute(makeup_total: float, circulation_total: float) -> dict:
    if makeup_total < 0:
        fail("OUT_OF_RANGE", "--makeup-total 不能是负数")
    if circulation_total <= 0:
        fail("OUT_OF_RANGE", "--circulation-total 要大于 0")
    rate = round(makeup_total / circulation_total * 100, 2)
    return {"loss_rate": rate}


def main() -> None:
    parser = Parser(description=__doc__)
    parser.add_argument("--makeup-total", type=number, required=True, help="补水量合计，m³")
    parser.add_argument("--circulation-total", type=number, required=True, help="循环水量合计，m³")
    args = parser.parse_args()
    print(json.dumps(compute(args.makeup_total, args.circulation_total), ensure_ascii=False))


if __name__ == "__main__":
    main()`;

// object files are listed in this order (the walkthrough's tree)
export const OBJECT_FILE_ORDER = ['换热站', '一次网', '二次网', '板式换热器', '补水泵', '补水箱', '定压点', '调度中心', '循环泵', '运行班组',
  '热源厂', '软化水设备', '分段阀', '温度传感器', '压力表', '流量计', '片区', '用户'];

// ---------- data source ----------
export type TableDef = { name: string; comment: string; columns: [string, string, string][] };
export const TABLES: TableDef[] = [
  { name: 'pump_spec', comment: '规格表', columns: [['pump_id', 'varchar', '泵编号'], ['model', 'varchar', '型号'], ['rated_flow', 'numeric', '额定流量 (m³/h)'], ['max_flow', 'numeric', '最大流量 (m³/h)'], ['station_no', 'varchar', '站号']] },
  { name: 'pump_status', comment: '运行状态表', columns: [['pump_id', 'varchar', '泵编号'], ['state', 'varchar', '运行状态'], ['freq_hz', 'numeric', '运行频率'], ['ts', 'timestamp', '采集时间']] },
  { name: 'makeup_flow', comment: '补水量表', columns: [['pump_no', 'varchar', '泵号'], ['station_no', 'varchar', '站号'], ['net_id', 'varchar', '管网编号'], ['hourly_m3', 'numeric', '小时补水量'], ['hour', 'timestamp', '小时']] },
  { name: 'net_flow', comment: '管网流量表', columns: [['net_id', 'varchar', '管网编号'], ['station_no', 'varchar', '站号'], ['circ_m3h', 'numeric', '循环水量'], ['supply_temp', 'numeric', '供水温度'], ['return_temp', 'numeric', '回水温度']] },
  { name: 'station_info', comment: '换热站表', columns: [['station_no', 'varchar', '站号'], ['name', 'varchar', '站名'], ['district', 'varchar', '片区']] },
  { name: 'tank_spec', comment: '补水箱表', columns: [['tank_id', 'varchar', '水箱编号'], ['pump_id', 'varchar', '泵编号'], ['volume_m3', 'numeric', '容积'], ['level_pct', 'numeric', '液位']] },
  { name: 'pressure_point', comment: '定压点表', columns: [['point_id', 'varchar', '定压点编号'], ['net_id', 'varchar', '管网编号'], ['set_mpa', 'numeric', '设定压力'], ['now_mpa', 'numeric', '实测压力']] },
  { name: 'dispatch_center', comment: '调度中心表', columns: [['center_id', 'varchar', '编号'], ['name', 'varchar', '名称']] },
  { name: 'valve_info', comment: '阀门表', columns: [['valve_id', 'varchar', '阀门编号'], ['net_id', 'varchar', '管网编号']] },
  { name: 'sensor_reading', comment: '传感器读数表', columns: [['sensor_id', 'varchar', '传感器编号'], ['value', 'numeric', '读数']] },
  { name: 'shift_log', comment: '交接班记录表', columns: [['shift_id', 'varchar', '班次'], ['note', 'text', '记录']] },
  { name: 'heat_user', comment: '热用户表', columns: [['user_no', 'varchar', '户号'], ['station_no', 'varchar', '站号']] },
];

export const PUMP_SAMPLE = [
  { pump_id: 'P-07', model: 'BZ-80', rated_flow: '45.0', max_flow: '52.0', station_no: 'S03' },
  { pump_id: 'P-08', model: 'BZ-80', rated_flow: '45.0', max_flow: '52.0', station_no: 'S03' },
  { pump_id: 'P-09', model: 'BZ-100', rated_flow: '60.0', max_flow: '70.0', station_no: 'S03' },
  { pump_id: 'P-10', model: 'BZ-100', rated_flow: '60.0', max_flow: '70.0', station_no: 'S04' },
  { pump_id: 'P-11', model: 'BZ-80', rated_flow: '45.0', max_flow: '52.0', station_no: 'S04' },
];
