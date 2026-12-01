// Preview stand-ins for onto-hub, onto-data and kb-gateway behind the plugin backend, with the two scripted runs
// of the design (synthetic heating-station data). Cards change over time exactly as the contract describes:
// one state per change, pushed on the run's card stream with the times in the state.
import { setSocketFactory } from '../stream';

type Json = Record<string, unknown>;

interface FakeCard {
  card_id: string;
  run_id: string;
  type: string;
  rev: number;
  state: Json;
  actions: Array<{ id: string; label: string; enabled: boolean }>;
}

export type Segment = { kind: 'text'; text: string; at: number } | { kind: 'card'; card: string; type: string };

const iso = (ms: number) => new Date(ms).toISOString();
const later = (seconds: number, fn: () => void) => window.setTimeout(fn, seconds * 1000);

// ---- fixtures ---------------------------------------------------------------------------------------------

const KBS = [
  { id: 'kb_demo0003', name: '换热站运维知识库', stats: { documents: 128 },
    folders: [{ path: '运行规程', documents: 46 }, { path: '设备手册', documents: 52 }, { path: '检修记录 2025', documents: 24 }] },
  { id: 'kb_demo0004', name: '供热客服话术', stats: { documents: 34 } },
  { id: 'kb_demo0005', name: '安全生产制度', stats: { documents: 211 } },
  { id: 'kb_demo0006', name: '年报资料', stats: { documents: 18 } },
];

function packages(current: string) {
  return [
    { id: 'pkg_demo0004', name: '换热站运维本体', status: 'published', current_version: current, latest_version: current,
      counts: { objects: 18, operations: current === '1.3.0' ? 11 : 9 } },
    { id: 'pkg_demo0007', name: '安全生产本体', status: 'published', current_version: '2.0.1', latest_version: '2.0.1',
      counts: { objects: 32, operations: 14 } },
    { id: 'pkg_demo0009', name: '供热客服本体', status: 'building', current_version: null, latest_version: null },
    { id: 'pkg_demo0013', name: '设备台账本体', status: 'draft', current_version: null, latest_version: null },
  ];
}

function versions(current: string) {
  const list = current === '1.3.0' ? ['1.3.0', '1.2.0', '1.1.0'] : ['1.2.0', '1.1.0', '1.0.0'];
  return list.map((version) => ({ version, is_current: version === current }));
}

const SQL1 = `SELECT date_trunc('hour', ts) AS hour,
       sum(hourly_m3)        AS makeup_m3h
FROM   makeup_flow
WHERE  station_no = 'S03'
  AND  ts >= '2026-11-29' AND ts < '2026-11-30'
GROUP  BY 1 ORDER BY 1;`;

const HOURLY = ['18.2', '18.4', '18.9', '19.1', '18.7', '18.3', '18.5', '18.6', '18.8', '18.4', '18.6', '18.9',
  '18.7', '18.5', '18.4', '18.6', '18.8', '18.7', '18.5', '18.6', '18.4', '18.7', '18.6', '18.5'];

const EVIDENCE: Record<string, Json> = {
  'ev-q': {
    kind: 'query', connector: { name: '运行数据库', type: 'postgresql' }, generated_by: 'mapping', account: 'readonly', elapsed_ms: 31,
    queries: [
      { title: '补水量', statement: SQL1, language: 'sql', columns: ['hour', 'makeup_m3h'],
        rows: HOURLY.map((value, h) => [`${String(h).padStart(2, '0')}:00`, value]), row_count: 24,
        highlight_column: 'makeup_m3h', note: '共 24 行 · 日均 **18.6** m³/h' },
      { title: '循环水量', statement: "SELECT avg(circ_m3h) FROM net_flow\nWHERE  station_no = 'S03' AND day = '2026-11-29';",
        language: 'sql', columns: ['avg'], rows: [[1330]], row_count: 1, note: '1 行 · **1,330** m³/h' },
    ],
  },
  'ev-calc': {
    kind: 'calc', script: { path: 'scripts/calc_loss_rate.py', package_version: '1.3.0' }, elapsed_ms: 400, exit_code: 0,
    input: { station: 'S03', day: '2026-11-29', makeup_m3h: 18.6, circ_m3h: 1330 },
    output: { loss_rate: 1.4, over_report: true, over_leak: false },
    sandbox: { network: false, files: 'package_readonly', timeout_s: 10, mode: 'jiuwenbox' },
    source: 'def run(station, day):\n    makeup = query("补水泵.小时补水量", ...)\n    circ = query("一次网.循环水量", ...)\n'
      + '    rate = round(sum(makeup) / sum(circ) * 100, 2)\n    return result(loss_rate=rate, over_report=rate > 1.0)',
  },
  'ev-p12': {
    kind: 'source',
    doc: { kind: 'kb', kb_id: 'kb_demo0003', doc_id: 'doc_demo01', title: '一次网运行调度规程（2025 修订）.pdf',
      kb_name: '换热站运维知识库', folder: '运行规程/一次网', page: 12, locator: '4.2 节' },
    header: { title: '一次网运行调度规程（2025 修订）', section: '第四章 失水与补水' },
    page_text: [
      { kind: 'h3', text: '第四章　失水与补水' },
      { kind: 'h4', text: '4.1　一般规定' },
      { kind: 'p', text: '一次网补水由热源厂定压补水系统承担，各换热站不得擅自从一次网取水。调度中心按小时汇总各热源补水量，计算全网失水率，并在运行日志中记录补水泵运行台数、定压点压力和补水箱液位。' },
      { kind: 'h4', text: '4.2　失水量控制' },
      { kind: 'p', highlight: true, text: '一次网小时失水率超过循环水量的 1% 时，值班员应在 15 分钟内报告调度中心，说明失水量、补水泵运行台数和定压点压力；调度中心核实后通知相关区域运行班组排查。' },
      { kind: 'p', text: '小时失水率超过 2%，或定压点压力 10 分钟内下降 0.05 MPa 以上时，按《管网泄漏处置流程》启动查漏，必要时分段关阀隔离。' },
    ],
    footer: '— 12 —',
  },
};

// ---- the stand-in services --------------------------------------------------------------------------------

const cards = new Map<string, FakeCard>();
const feeds = new Map<string, Array<{ seq: number; event: string; data: unknown }>>();
const feedListeners = new Set<(runId: string) => void>();
const contexts = new Map<string, Json>();
const segments: Segment[] = [];
const segmentListeners = new Set<() => void>();
let currentVersion = '1.3.0';
let cardSeq = 0;
let runSeq = 0;

export function configure(options: { current?: string }): void {
  if (options.current) currentVersion = options.current;
}

export function onSegments(listener: () => void): () => void {
  segmentListeners.add(listener);
  return () => segmentListeners.delete(listener);
}

export function currentSegments(): Segment[] {
  return segments;
}

function addSegment(segment: Segment): void {
  segments.push(segment);
  for (const listener of segmentListeners) listener();
}

function pushCard(card: FakeCard): void {
  const log = feeds.get(card.run_id) || [];
  feeds.set(card.run_id, log);
  log.push({ seq: log.length + 1, event: 'card', data: { card_id: card.card_id, rev: card.rev, state: card.state, actions: card.actions } });
  for (const listener of feedListeners) listener(card.run_id);
}

function newCard(runId: string, type: string, state: Json, actions: string[] = []): FakeCard {
  cardSeq += 1;
  const card: FakeCard = {
    card_id: `crd_demo${String(cardSeq).padStart(4, '0')}`, run_id: runId, type, rev: 1,
    state: { t: iso(Date.now()), ...state }, actions: actions.map((id) => ({ id, label: id, enabled: true })),
  };
  cards.set(card.card_id, card);
  pushCard(card);
  addSegment({ kind: 'card', card: card.card_id, type });
  return card;
}

function change(card: FakeCard, patch: Json | ((state: Json) => Json), actions?: string[]): void {
  card.state = typeof patch === 'function' ? patch(card.state) : { ...card.state, ...patch };
  if (actions) card.actions = actions.map((id) => ({ id, label: id, enabled: true }));
  card.rev += 1;
  pushCard(card);
}

const text = (value: string) => addSegment({ kind: 'text', text: value, at: Date.now() });

// ---- consumer run -----------------------------------------------------------------------------------------

const PATH = [
  ['换热站', 'object', '3 号站'], ['一次网', 'object', '循环水量 1,330 m³/h'], ['补水泵', 'object', '补水量 18.6 m³/h'],
  ['失水率计算', 'operation', '沙箱 0.4 s'], ['失水率', 'metric', '1.40%'], ['失水率超限上报', 'rule', '> 1% 命中'],
  ['调度中心', 'object', '15 分钟内上报'],
];
const RELATIONS = ['供热', '补水', '输入', '算出', '触发', '上报给'];

function consumeAfterConfirm(runId: string): void {
  const steps = [['查运行数据', 'makeup_flow · 3 号站 · 11-29', '24 行', 'query_data'], ['运行脚本', 'calc_loss_rate.py', '沙箱 0.4 s', 'run_script'],
    ['匹配规则', '失水率超限上报', '命中', 'match_rule'], ['检索知识库', '换热站运维知识库', '3 处命中', 'search_kb']];
  let stepCard: FakeCard | null = null;
  steps.forEach(([label, target, result, kind], i) => {
    later(0.5 + i * 1.1, () => {
      const item = { kind, label, target, result, state: 'running', t0: iso(Date.now()) };
      if (!stepCard) stepCard = newCard(runId, 'steps', { items: [item] });
      else change(stepCard, (s) => ({ ...s, items: [...(s.items as Json[]), item] }));
      later(1.0, () => change(stepCard as FakeCard, (s) => ({
        ...s, items: (s.items as Json[]).map((it, k) => (k === i ? { ...it, state: 'done', t1: iso(Date.now()) } : it)),
      })));
    });
  });
  later(5.0, () => {
    const path = newCard(runId, 'reasoning_path', { nodes: [], edges: [], context_nodes: [] });
    PATH.forEach(([label, type, value], i) => later(0.4 + i * 0.5, () => change(path, (s) => ({
      ...s,
      nodes: [...(s.nodes as Json[]), { id: `n${i}`, no: i + 1, label, type, value, t: iso(Date.now()) }],
      edges: i > 0 ? [...(s.edges as Json[]), { from: `n${i - 1}`, to: `n${i}`, label: RELATIONS[i - 1] }] : s.edges,
      context_nodes: i === PATH.length - 1
        ? [{ id: 'd1', label: '板式换热器', type: 'object' }, { id: 'd2', label: '补水箱', type: 'object' }, { id: 'd3', label: '定压点', type: 'object' }]
        : s.context_nodes,
    }))));
  });
  later(9.4, () => {
    const answer = newCard(runId, 'answer', {
      streaming: true,
      blocks: [
        { kind: 'b', text: '3 号站 11 月 29 日失水率 1.40%，超过 1% 的上报线。', cites: [] },
        { kind: 'li', text: '小时补水量 18.6 m³/h，循环水量 1,330 m³/h', cites: [{ kind: 'data', label: '运行数据库', evidence_id: 'ev-q' }] },
        { kind: 'li', text: '失水率 = 18.6 ÷ 1,330 × 100% = 1.40%', cites: [{ kind: 'script', label: 'calc_loss_rate.py', evidence_id: 'ev-calc' }] },
        { kind: 'p', text: '应在 15 分钟内报告调度中心，说明失水量、补水泵运行台数和定压点压力',
          cites: [{ kind: 'rule', label: '失水率超限上报' }, { kind: 'source', label: '一次网运行调度规程 · 第 12 页', evidence_id: 'ev-p12' }] },
        { kind: 'p', text: '未超过 2%，暂不需要启动查漏', cites: [{ kind: 'source', label: '管网泄漏处置流程 · 第 2 页' }] },
      ],
    });
    later(4.6, () => change(answer, { streaming: false }));
    later(5.0, () => newCard(runId, 'evidence_chain', {
      package_version: '1.3.0', data_as_of: '2026-11-30T00:00:00+08:00',
      rows: [
        { conclusion: { title: '失水率 1.40%', sub: '3 号站 · 11 月 29 日' },
          middle: [{ evidence_id: 'ev-calc', kind: 'calc', title: 'calc_loss_rate.py', sub: '沙箱运行 · 0.4 s' }],
          leaves: [{ evidence_id: 'ev-q', kind: 'query', title: '补水量 18.6 m³/h', sub: 'makeup_flow · 24 行' },
            { evidence_id: 'ev-q', kind: 'query', title: '循环水量 1,330 m³/h', sub: 'net_flow · 24 行' }] },
        { conclusion: { title: '超过 1%，要上报', sub: '15 分钟内报告调度中心' },
          middle: [{ kind: 'rule', title: '失水率超限上报', sub: '本体包 v1.3.0 · rules/' }],
          leaves: [{ evidence_id: 'ev-p12', kind: 'source', title: '一次网运行调度规程', sub: '第 12 页 · 4.2 节' },
            { kind: 'source', title: '失水补水管理规定', sub: '第 3 条' }] },
      ],
    }));
  });
}

function startConsume(runId: string): void {
  later(0.9, () => newCard(runId, 'open_package', { package: '换热站运维本体', version: '1.3.0', objects: 18, done: true }));
  later(2.2, () => newCard(runId, 'datasource_setup', {
    objects: ['补水泵', '一次网', '换热站'], mode: null, log: [], ready: false, confirmed: false,
  }, ['auto', 'manual', 'adjust', 'confirm']));
}

const AI_LOG = [
  ['ok', '找到连接器 运行数据库', 'PostgreSQL · 只读'], ['ok', '读表结构', '12 张表'], ['ok', '配置 补水泵 · 一次网 · 换热站', '12 个属性'],
  ['ok', '试查 `makeup_flow` · 3 号站 · 11-29', '24 行'], ['warn', '额定流量、补水量表的关联键没有把握', '本题用不到'],
];

// ---- modeling run ------------------------------------------------------------------------------------------

function startModel(runId: string): void {
  later(0.8, () => {
    const material = newCard(runId, 'material_analysis', {
      summary: '读取运行规程 46 份', done: false,
      groups: [{ name: '一次网', used: 12, total: 18 }, { name: '应急处置', used: 4, total: 7 }, { name: '二次网', used: 0, total: 21 }],
    });
    later(2.6, () => change(material, { done: true, summary: '46 份 · 选用 16 份' }));
  });
  later(5.6, () => text('提取对象：18 个，和 v1.2.0 一致；有一处要你确认。'));
  later(6.2, () => newCard(runId, 'question', {
    title: '「补水装置」和已有对象「补水泵」是同一个吗？',
    background: '补水装置启停由定压点压力控制，压力低于设定值 0.02 MPa 时自动启动。',
    cite: { anchor: 'file:resource/规程/一次网运行调度规程.pdf#p:13',
      doc: { kind: 'kb', title: '一次网运行调度规程（2025 修订）.pdf', page: 13, kb_name: '换热站运维知识库' }, resolvable: true },
    options: [{ id: 'merge', label: '同一个，作为别名合并', recommended: true }, { id: 'new', label: '不同，新建对象' },
      { id: 'skip', label: '先跳过' }],
    answered: false,
  }, ['select', 'answer']));
}

function modelAfterAnswer(runId: string): void {
  later(2.2, () => text('提取操作：新增「管网泄漏处置」「分段关阀」「补水量核算」。'));
  later(4.0, () => text('提取规则与指标：新增 3 条规则，修改「失水率超限上报」阈值 1.5% → 1%。'));
  later(5.8, () => newCard(runId, 'check', {
    passed: true,
    items: [{ id: 'structure', label: '结构与引用检查', status: 'ok', value: '通过' },
      { id: 'provenance', label: '条目出处', status: 'ok', value: '50 / 55' },
      { id: 'mapping', label: '还没接数据源，属性对不上数据', status: 'warn', value: '不挡发布', blocking: false }],
  }));
  later(6.8, () => newCard(runId, 'publish', {
    version: '1.3.0', counts: { objects: 18, operations: 11, rules: 13, metrics: 6 }, delta: { operations: 3, rules: 3 }, published: false,
    package_id: 'pkg_demo0004',
    changes: { added: { operations: 3, rules: 3 }, modified: [{ type: 'rule', key: '失水率超限上报', summary: '阈值 1.5% → 1%' }], removed: [] },
  }, ['view_changes', 'publish']));
}

// ---- requests ----------------------------------------------------------------------------------------------

export function startRun(agent: 'model' | 'consume'): string {
  runSeq += 1;
  const runId = `run_demo${runSeq}`;
  segments.length = 0;
  if (agent === 'consume') startConsume(runId);
  else startModel(runId);
  return runId;
}

function cardAction(card: FakeCard, action: string, args: Json): FakeCard {
  if (card.type === 'datasource_setup' && action === 'auto') {
    change(card, { mode: 'ai' });
    AI_LOG.forEach(([status, line, result], i) => later(0.5 + i * 0.7, () => change(card, (s) => ({
      ...s, log: [...(s.log as Json[]), { status, text: line, result, t: iso(Date.now()) }],
    }))));
    later(3.6, () => change(card, { ready: true }));
  } else if (card.type === 'datasource_setup' && action === 'confirm') {
    change(card, { confirmed: true, summary: '运行数据库 · AI 配置 3 个对象 · 2 处待确认' });
    for (const [key, ctx] of contexts) contexts.set(key, { ...ctx, connectors: [{ id: 'con_demo01', name: '运行数据库' }] });
    consumeAfterConfirm(card.run_id);
  } else if (card.type === 'question' && action === 'select') {
    change(card, { selected: args.option_id });
  } else if (card.type === 'question' && action === 'answer') {
    change(card, { selected: args.option_id, answered: true });
    modelAfterAnswer(card.run_id);
  } else if (card.type === 'publish' && action === 'view_changes') {
    change(card, { changes_open: true });
  } else if (card.type === 'publish' && action === 'publish') {
    change(card, { published: true });
    later(0.8, () => newCard(card.run_id, 'published_line', { package_id: 'pkg_demo0004', version: '1.3.0', default_for_new: true }));
  }
  return card;
}

function reply(status: number, body: unknown) {
  return { status, body, headers: { 'content-type': 'application/json' } };
}

export async function fakeRequest(params: Json): Promise<unknown> {
  const service = params.service as string;
  const method = (params.method as string) || 'GET';
  const path = params.path as string;
  const parts = path.split('/').filter(Boolean);
  if (service === 'kb' && path === '/v1/kbs') return reply(200, { items: KBS.map(({ folders, ...kb }) => kb) });
  if (service === 'kb' && parts[2] && parts[3] === 'folders') {
    return reply(200, { items: KBS.find((kb) => kb.id === parts[2])?.folders || [] });
  }
  if (service === 'data' && path === '/v1/connectors') {
    return reply(200, [{ id: 'con_demo01', name: '运行数据库', type: 'postgresql' }, { id: 'con_demo02', name: '管网图谱', type: 'neo4j' }]);
  }
  if (path === '/v1/packages') return reply(200, { items: packages(currentVersion), total: 4 });
  if (parts[1] === 'packages' && parts[3] === 'versions') return reply(200, { items: versions(currentVersion) });
  if (parts[1] === 'sessions' && parts[3] === 'context') {
    const key = parts[2];
    if (method === 'PUT') contexts.set(key, { ...(params.body as Json), locked: false });
    const ctx = contexts.get(key);
    return ctx ? reply(200, ctx) : reply(404, { error: { code: 'not_found', message: '会话不存在' } });
  }
  if (parts[1] === 'cards') {
    const card = cards.get(parts[2]);
    if (!card) return reply(404, { error: { code: 'not_found', message: '卡片不存在' } });
    if (method === 'POST' && parts[3] === 'actions') return reply(200, cardAction(card, parts[4], ((params.body as Json)?.args as Json) || {}));
    return reply(200, card);
  }
  if (parts[1] === 'evidence') {
    const ev = EVIDENCE[parts[2]];
    return ev ? reply(200, ev) : reply(404, { error: { code: 'not_found', message: '证据不存在' } });
  }
  return reply(404, { error: { code: 'not_found', message: `预览里没有 ${path}` } });
}

// ---- the plugin socket ------------------------------------------------------------------------------------

class FakeSocket {
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  private subs = new Map<string, { runId: string; sent: number }>();
  private listener = (runId: string) => this.flush(runId);

  constructor() {
    feedListeners.add(this.listener);
    window.setTimeout(() => this.onopen?.(), 0);
  }

  send(text: string): void {
    const msg = JSON.parse(text) as { type: string; id: string; path?: string; after?: number };
    if (msg.type === 'unsubscribe') {
      this.subs.delete(msg.id);
      return;
    }
    const runId = /^\/v1\/runs\/([^/]+)\/cards\/events$/.exec(msg.path || '')?.[1];
    if (!runId) return;
    this.subs.set(msg.id, { runId, sent: msg.after || 0 });
    window.setTimeout(() => this.flush(runId), 0);
  }

  private flush(runId: string): void {
    for (const [id, sub] of this.subs) {
      if (sub.runId !== runId) continue;
      for (const event of (feeds.get(runId) || []).slice(sub.sent)) {
        sub.sent = event.seq;
        this.onmessage?.({ data: JSON.stringify({ type: 'event', id, ...event }) });
      }
    }
  }

  close(): void {
    feedListeners.delete(this.listener);
  }
}

setSocketFactory(() => new FakeSocket() as unknown as WebSocket);
