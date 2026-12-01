// In-memory onto-data side of the mock (ontology-data/v1 §3–§5), including the
// versioning rule "补空不改版，改动出修订版" and auto-mapping jobs that stream events.

import type {
  Autofill, Connector, ConnectorSchema, ConnectorTest, ConnectorType, GraphMappingItem, Mapping, MappingObject, MappingOp,
  MappingRelation, MappingTest, TestResult,
} from '../api/types.ts';
import * as D from './data.ts';

const clone = <T>(v: T): T => JSON.parse(JSON.stringify(v)) as T;

type MappingSet = { rev: number; objects: MappingObject[]; relations: MappingRelation[]; log: Mapping['log'] };
type Draft = { version: string; base_rev: number; ops: Map<string, MappingOp> };

const RAW = 'pump_spec';

function initialObjects(): MappingObject[] {
  const chatAt = '2026-11-30T10:03:00+08:00';
  const unconfigured = (key: string): MappingObject => ({
    key, connector_id: null, tables: [], identity: '编号',
    attributes: D.objectDef(key).attrs.map(([k]) => ({ key: k, table: null, column: null, status: 'missing' })),
  });
  return [
    {
      key: '补水泵', connector_id: D.RUN_DB, origin: 'chat', configured_at: chatAt, identity: '泵编号',
      tables: [
        { name: RAW, label: '规格表', role: 'primary', grain: '一台泵一行' },
        { name: 'pump_status', label: '运行状态表', role: 'detail', grain: '一台泵多行', pick: 'latest', order_by: 'ts', join: { from: ['pump_spec.pump_id'], to: ['pump_status.pump_id'], confidence: 0.96, status: 'auto' } },
        {
          name: 'makeup_flow', label: '补水量表', role: 'detail', grain: '按小时一行', pick: 'series',
          join: { from: ['pump_spec.station_no'], to: ['makeup_flow.station_no'], confidence: 0.64, status: 'pending', candidates: [{ from: ['pump_spec.pump_id'], to: ['makeup_flow.pump_no'], confidence: 0.58, label: '泵编号' }] },
        },
      ],
      attributes: [
        { key: '泵编号', table: RAW, column: 'pump_id', status: 'auto', confidence: 0.99 },
        { key: '型号', table: RAW, column: 'model', status: 'auto', confidence: 0.97 },
        {
          key: '额定流量', table: RAW, column: 'rated_flow', status: 'pending', confidence: 0.62,
          candidates: [
            { table: RAW, column: 'rated_flow', confidence: 0.62, reason: '铭牌参数表里额定流量是 45 和 60，和 rated_flow 一致。' },
            { table: RAW, column: 'max_flow', confidence: 0.41, reason: '注释「最大流量 (m³/h)」' },
          ],
        },
        { key: '运行状态', table: 'pump_status', column: 'state', status: 'auto', confidence: 0.98 },
        { key: '运行频率', table: 'pump_status', column: 'freq_hz', status: 'auto', confidence: 0.97 },
        { key: '小时补水量', table: 'makeup_flow', column: 'hourly_m3', status: 'auto', confidence: 0.95 },
      ],
      notes: [
        { status: 'ok', text: '规格表：泵编号不重复，一台泵一行，作主表' },
        { status: 'ok', text: '运行状态表：也有泵编号，值全部对得上' },
        { status: 'warn', text: '补水量表：两表都有站号；泵编号列名不同（pump_no），没有把握' },
      ],
    },
    {
      key: '一次网', connector_id: D.RUN_DB, origin: 'chat', configured_at: chatAt, identity: '编号',
      tables: [{ name: 'net_flow', label: '管网流量表', role: 'primary', grain: '一行一个一次网' }],
      attributes: [
        { key: '循环水量', table: 'net_flow', column: 'circ_m3h', status: 'auto', confidence: 0.96 },
        { key: '供水温度', table: 'net_flow', column: 'supply_temp', status: 'auto', confidence: 0.94 },
        { key: '回水温度', table: 'net_flow', column: 'return_temp', status: 'auto', confidence: 0.94 },
      ],
    },
    {
      key: '换热站', connector_id: D.RUN_DB, origin: 'chat', configured_at: chatAt, identity: '站号',
      tables: [{ name: 'station_info', label: '换热站表', role: 'primary', grain: '一行一个换热站' }],
      attributes: [
        { key: '站号', table: 'station_info', column: 'station_no', status: 'auto', confidence: 0.99 },
        { key: '站名', table: 'station_info', column: 'name', status: 'auto', confidence: 0.98 },
        { key: '片区', table: 'station_info', column: 'district', status: 'auto', confidence: 0.92 },
      ],
    },
    unconfigured('补水箱'), unconfigured('定压点'), unconfigured('调度中心'),
  ];
}

// what "AI 自动配置" finds for the objects that are not configured yet
function aiResult(key: string, at: string): MappingObject | null {
  const one = (table: string, label: string, attrs: [string, string, number][]): MappingObject => ({
    key, connector_id: D.RUN_DB, origin: 'ai', configured_at: at, identity: '编号',
    tables: [{ name: table, label, role: 'primary', grain: `一行一个${key}` }],
    attributes: attrs.map(([k, c, conf]) => (c ? { key: k, table, column: c, status: 'auto', confidence: conf } : { key: k, table: null, column: null, status: 'missing' })),
    notes: [{ status: 'ok', text: `${label}：一行一个${key}，作主表` }],
  });
  if (key === '补水箱') return one('tank_spec', '补水箱表', [['容积', 'volume_m3', 0.91], ['液位', 'level_pct', 0.9]]);
  if (key === '定压点') return one('pressure_point', '定压点表', [['设定压力', 'set_mpa', 0.93], ['实测压力', 'now_mpa', 0.92]]);
  if (key === '调度中心') return one('dispatch_center', '调度中心表', [['名称', 'name', 0.95], ['值班电话', '', 0]]);
  return null;
}

const INITIAL_RELATIONS: MappingRelation[] = [
  { source: '补水泵', label: '归属', target: '换热站', join: { from: ['pump_spec.station_no'], to: ['station_info.station_no'] }, confidence: 0.97, status: 'auto' },
  { source: '补水泵', label: '补水', target: '一次网', join: { from: ['makeup_flow.net_id'], to: ['net_flow.net_id'] }, confidence: 0.93, status: 'auto' },
  { source: '一次网', label: '供热', target: '换热站', join: { from: ['net_flow.station_no'], to: ['station_info.station_no'] }, confidence: 0.95, status: 'auto' },
];
const AI_RELATIONS: MappingRelation[] = [
  { source: '补水箱', label: '供水', target: '补水泵', join: { from: ['tank_spec.pump_id'], to: ['pump_spec.pump_id'] }, confidence: 0.88, status: 'auto' },
  { source: '定压点', label: '监测', target: '一次网', join: { from: ['pressure_point.net_id'], to: ['net_flow.net_id'] }, confidence: 0.9, status: 'auto' },
];

const FIELDS_SQL = (port: string): ConnectorType['fields'] => [
  { key: 'host', label: '地址', required: true, input: 'text', placeholder: 'db.example.com' },
  { key: 'port', label: '端口', required: true, input: 'number', placeholder: port },
  { key: 'database', label: '数据库', required: true, input: 'text' },
  { key: 'username', label: '账号', required: true, input: 'text' },
  { key: 'password', label: '密码', required: true, secret: true, input: 'password' },
  { key: 'readonly', label: '只读', input: 'switch' },
];

export const CONNECTOR_TYPES: ConnectorType[] = [
  { type: 'postgresql', label: 'PostgreSQL', kind: 'relational', fields: FIELDS_SQL('5432') },
  { type: 'mysql', label: 'MySQL', kind: 'relational', fields: FIELDS_SQL('3306') },
  { type: 'sqlserver', label: 'SQL Server', kind: 'relational', fields: FIELDS_SQL('1433') },
  {
    type: 'neo4j', label: 'Neo4j', kind: 'graph', fields: [
      { key: 'uri', label: '地址', required: true, input: 'text', placeholder: 'bolt://graph.example.com:7687' },
      { key: 'database', label: '数据库', required: true, input: 'text' },
      { key: 'username', label: '账号', required: true, input: 'text' },
      { key: 'password', label: '密码', required: true, secret: true, input: 'password' },
      { key: 'readonly', label: '只读', input: 'switch' },
    ],
  },
];

export type JobEventRec = { seq: number; event: string; data: unknown };
export type Job = { id: string; events: JobEventRec[]; ended: boolean; listeners: Set<(e: JobEventRec | null) => void>; connectorId: string | null };

export type Timer = (fn: () => void, ms: number) => void;

export class DataState {
  sets = new Map<string, MappingSet>();
  draft: Draft | null = null;
  graph: { connector_id: string; items: GraphMappingItem[] }[] = [];
  connectors: Connector[] = [{
    id: D.RUN_DB, name: '运行数据库', type: 'postgresql', status: 'connected', created_by: { id: D.ME.id, name: D.ME.name },
    config: { host: 'db.example.com', port: 5432, database: 'heating_ops', username: 'reader', readonly: true },
    used_by: [{ package_id: D.PID, name: D.PKG_NAME, objects_mapped: 3 }],
  }];
  jobs = new Map<string, Job>();
  private jobSeq = 0;
  onChange: (kind: string) => void = () => undefined;
  timer: Timer = (fn, ms) => {
    setTimeout(fn, ms);
  };
  clock: () => string = () => new Date().toISOString();

  constructor() {
    for (const v of ['1.3.0', '1.2.0', '1.1.0']) {
      this.sets.set(v, { rev: 7, objects: initialObjects(), relations: clone(INITIAL_RELATIONS), log: [{ at: '2026-11-30T10:03:00+08:00', origin: 'chat', by: { id: D.ME.id, name: D.ME.name }, text: '消费对话中，AI 配了补水泵、一次网、换热站' }] });
    }
  }

  set(ver: string): MappingSet {
    let s = this.sets.get(ver);
    if (!s) {
      s = { rev: 1, objects: initialObjects(), relations: clone(INITIAL_RELATIONS), log: [] };
      this.sets.set(ver, s);
    }
    return s;
  }

  // ---------- views ----------
  private viewObjects(ver: string, useDraft: boolean): { objects: MappingObject[]; relations: MappingRelation[] } {
    const s = this.set(ver);
    const objects = clone(s.objects);
    if (useDraft && this.draft?.version === ver) for (const op of this.draft.ops.values()) applyOp(objects, op, true);
    return { objects, relations: clone(s.relations) };
  }

  objectsFor(ver: string): MappingObject[] {
    return this.viewObjects(ver, true).objects;
  }

  objectView(ver: string, key: string): MappingObject | undefined {
    return this.viewObjects(ver, false).objects.find((o) => o.key === key);
  }

  usedTables(ver: string): string[] {
    const out: string[] = [];
    for (const o of this.set(ver).objects) for (const t of o.tables) if (!out.includes(t.name)) out.push(t.name);
    return out;
  }

  summary(ver: string) {
    const objects = this.viewObjects(ver, false).objects;
    let mapped = 0;
    let total = 0;
    let pending = 0;
    let missing = 0;
    let skipped = 0;
    for (const o of objects) {
      total += o.attributes.length;
      if (!o.tables.length) continue;
      for (const a of o.attributes) {
        if (a.column && a.status !== 'missing' && a.status !== 'skipped') mapped += 1;
        if (a.status === 'pending') pending += 1;
        if (a.status === 'missing') missing += 1;
        if (a.status === 'skipped') skipped += 1;
      }
      pending += o.tables.filter((t) => t.join?.status === 'pending').length;
    }
    const configured = objects.filter((o) => o.tables.length).length;
    return { attributes: { mapped, total }, objects: { configured, total: objects.length }, pending, missing, skipped };
  }

  mapping(pid: string, ver: string): Mapping {
    const { objects, relations } = this.viewObjects(ver, true);
    const s = this.set(ver);
    const sum = this.summary(ver);
    const bound = new Set(this.graph.map((g) => g.connector_id));
    const graphBound = this.connectors.some((c) => c.type === 'neo4j' && bound.has(c.id));
    return {
      package_id: pid, version: ver, rev: s.rev,
      draft: this.draft?.version === ver ? { edits: this.draft.ops.size, base_rev: this.draft.base_rev } : null,
      summary: { attributes: sum.attributes, objects: sum.objects, pending: sum.pending, missing: sum.missing },
      objects, relations, graph: clone(this.graph), log: clone(s.log),
      suggestions: graphBound ? [] : [{ kind: 'graph', type: 'neo4j', name: '管网图谱', reason: '管段、阀门的连接关系', objects: ['一次网', '分段阀'] }],
    };
  }

  // contracts §3.2: object → data gateway resource, no tables or columns
  packageMappings(ver: string) {
    const objects = this.set(ver).objects.filter((o) => o.tables.length);
    return {
      mappings: objects.map((o) => ({
        provider_alias: 'data', resource: o.key, primary_key: [o.identity ?? '编号'],
        fields: Object.fromEntries(o.attributes.filter((a) => a.column).map((a) => [a.key, { source: a.key, type: 'string', required: false }])),
      })),
    };
  }

  // ---------- edits ----------
  patch(ver: string, ifMatch: string | undefined, ops: MappingOp[]): { status: number; body: unknown } {
    const s = this.set(ver);
    if (ifMatch && Number(ifMatch) !== s.rev) return { status: 409, body: { error: { code: 'conflict', message: '映射已被别人改过，请刷新' } } };
    const applied: { op: string; to: 'current' | 'draft' }[] = [];
    for (const op of ops) {
      const to = classify(this.viewObjects(ver, true).objects, op);
      if (to === 'current') {
        applyOp(s.objects, op, false);
        s.rev += 1;
        s.log.unshift({ at: this.clock(), origin: 'manual', by: { id: D.ME.id, name: D.ME.name }, text: describeOp(op) });
      } else {
        if (!this.draft || this.draft.version !== ver) this.draft = { version: ver, base_rev: s.rev, ops: new Map() };
        this.draft.ops.set(opKey(op), op);
      }
      applied.push({ op: op.op, to });
    }
    this.onChange('mapping.updated');
    return { status: 200, body: { rev: s.rev, draft: this.draft?.version === ver ? { edits: this.draft.ops.size, base_rev: this.draft.base_rev } : null, applied } };
  }

  discard(): void {
    this.draft = null;
    this.onChange('mapping.updated');
  }

  // returns the new version number; the caller registers it with the hub
  publish(next: (ver: string) => string): string | null {
    if (!this.draft) return null;
    const ver = this.draft.version;
    const { objects } = this.viewObjects(ver, true);
    for (const o of objects) {
      for (const t of o.tables) delete t.draft;
      for (const a of o.attributes) delete a.draft;
    }
    const nv = next(ver);
    const base = this.set(ver);
    this.sets.set(nv, { rev: 1, objects, relations: clone(base.relations), log: [{ at: this.clock(), origin: 'manual', by: { id: D.ME.id, name: D.ME.name }, text: `发布映射修订 v${nv}` }, ...clone(base.log)] });
    this.draft = null;
    return nv;
  }

  // ---------- connectors ----------
  schema(cid: string): ConnectorSchema | null {
    const c = this.connectors.find((x) => x.id === cid);
    if (!c) return null;
    if (c.type === 'neo4j') return { labels: [{ name: 'Pipe' }, { name: 'Valve' }, { name: 'Station' }, { name: 'Source' }], relationships: [{ type: 'CONNECTS' }, { type: 'FEEDS' }, { type: 'ISOLATES' }] };
    return {
      tables: D.TABLES.map((t) => ({
        name: t.name, comment: t.comment, row_estimate: 1000, primary_key: [t.columns[0][0]],
        columns: t.columns.map(([name, type, comment]) => ({ name, type, comment, nullable: true })),
      })),
    };
  }

  autofill(body: { type?: string; text?: string; attachment?: { name: string } }): Autofill {
    const text = body.text ?? '';
    const graph = /neo4j|bolt|图/i.test(text) || body.type === 'neo4j';
    const type = graph ? 'neo4j' : /mysql/i.test(text) ? 'mysql' : /sql ?server/i.test(text) ? 'sqlserver' : body.type ?? 'postgresql';
    const host = /([a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net))(?::(\d+))?/i.exec(text);
    const db = /库\s*[:：]?\s*([A-Za-z0-9_]+)/.exec(text);
    const user = /账号\s*[:：]?\s*([A-Za-z0-9_]+)/.exec(text);
    const readonly = /只读/.test(text);
    const config: Record<string, unknown> = {};
    const label = CONNECTOR_TYPES.find((t) => t.type === type)?.label ?? type;
    if (host) {
      if (type === 'neo4j') config.uri = `bolt://${host[1]}:${host[2] ?? '7687'}`;
      else {
        config.host = host[1];
        if (host[2]) config.port = Number(host[2]);
      }
    }
    if (db) config.database = db[1];
    if (user) config.username = user[1];
    if (readonly) config.readonly = true;
    const names = CONNECTOR_TYPES.find((t) => t.type === type)?.fields.filter((f) => !f.secret && config[f.key] !== undefined).map((f) => f.label) ?? [];
    const log: Autofill['log'] = [{ status: 'ok', text: `选类型 ${label}` }, { status: 'ok', text: `填好${names.join('、')}`, result: `${names.length} 项` }];
    if (body.attachment) log.push({ status: 'ok', text: graph ? '读图结构' : '读表结构', result: graph ? '节点 4 类 · 关系 3 类' : '12 张表' });
    log.push({ status: 'warn', text: '密码由你填写，AI 不读取' });
    return { type, config, log, schema_preview: body.attachment ? { labels: 4, relationships: 3 } : null };
  }

  test(body: { type: string; config: Record<string, unknown>; secrets?: Record<string, string>; connector_id?: string }): ConnectorTest {
    const hasSecret = Boolean(body.secrets?.password) || Boolean(body.connector_id);
    const graph = body.type === 'neo4j';
    const checks = [
      { id: 'reach', ok: true, detail: '可以连上' },
      { id: 'auth', ok: hasSecret, detail: hasSecret ? '账号密码正确' : '没有填密码' },
      { id: 'readonly', ok: hasSecret, detail: '账号只读' },
      { id: 'schema', ok: hasSecret, detail: graph ? '节点 4 类 · 关系 3 类' : '12 张表' },
    ];
    return {
      ok: hasSecret, elapsed_ms: 38, checks,
      summary: hasSecret ? `连接成功 · ${graph ? '节点 4 类 · 关系 3 类' : '12 张表'}` : '连接失败：没有填密码',
    };
  }

  createConnector(body: { name: string; type: string; config: Record<string, unknown> }): Connector {
    const id = `con_${String(this.connectors.length + 1).padStart(12, '0')}`;
    const c: Connector = { id, name: body.name, type: body.type, config: body.config, status: 'connected', created_by: { id: D.ME.id, name: D.ME.name }, used_by: [] };
    this.connectors.push(c);
    return c;
  }

  // ---------- trial queries ----------
  testMapping(ver: string, body: { object?: string; use_draft?: boolean }): MappingTest {
    const { objects } = this.viewObjects(ver, body.use_draft !== false);
    const list = objects.filter((o) => o.tables.length && (!body.object || o.key === body.object));
    return { results: list.map(trialResult), sample_label: '3 号站', sample_at: '2026-11-29T10:00:00+08:00' };
  }

  // ---------- auto mapping ----------
  startAuto(ver: string, body: { connector_id?: string; objects?: string[] }, onDone: () => void): string {
    this.jobSeq += 1;
    const id = `job_${String(this.jobSeq).padStart(4, '0')}`;
    const job: Job = { id, events: [], ended: false, listeners: new Set(), connectorId: body.connector_id ?? null };
    this.jobs.set(id, job);
    const c = this.connectors.find((x) => x.id === body.connector_id);
    if (c?.type === 'neo4j') this.runGraphJob(job, c, onDone);
    else this.runRelationalJob(job, ver, body.objects, onDone);
    return id;
  }

  clearJobs(): void {
    this.jobs.clear();
    this.jobSeq = 0;
  }

  private emit(job: Job, event: string, data: unknown): void {
    const rec = { seq: job.events.length + 1, event, data };
    job.events.push(rec);
    for (const l of job.listeners) l(rec);
  }

  private end(job: Job): void {
    job.ended = true;
    for (const l of job.listeners) l(null);
  }

  private steps(job: Job, plan: { id: string; result: () => string; at: number; dur: number; effect?: () => void }[], onDone: () => void): void {
    for (const s of plan) {
      this.timer(() => this.emit(job, 'step', { id: s.id, state: 'running' }), s.at);
      this.timer(() => {
        s.effect?.();
        this.emit(job, 'step', { id: s.id, state: 'done', result: s.result() });
      }, s.at + s.dur);
    }
    const last = plan[plan.length - 1];
    this.timer(() => {
      this.emit(job, 'finished', { summary: '完成' });
      this.end(job);
      onDone();
    }, last.at + last.dur + 50);
  }

  private runRelationalJob(job: Job, ver: string, only: string[] | undefined, onDone: () => void): void {
    const s = this.set(ver);
    const targets = s.objects.filter((o) => !o.tables.length && (!only || only.includes(o.key))).map((o) => o.key);
    const step = 2200;
    const ms = (i: number) => 400 + i * step;
    let tables = 0;
    this.steps(job, [
      { id: 'read_schema', at: ms(0), dur: 1800, result: () => '12 张表 · 186 个字段' },
      {
        id: 'map_objects', at: ms(1), dur: 1800, result: () => `${targets.length} 个对象 → ${tables} 张表`,
        effect: () => {
          const at = this.clock();
          for (const key of targets) {
            const r = aiResult(key, at);
            const i = s.objects.findIndex((o) => o.key === key);
            if (r && i >= 0) {
              s.objects[i] = r;
              tables += r.tables.length;
            }
          }
          s.rev += 1;
          s.log.unshift({ at, origin: 'ai', by: { id: D.ME.id, name: D.ME.name }, text: `AI 自动配置：配了${targets.join('、')}` });
          this.onChange('mapping.updated');
        },
      },
      { id: 'map_attributes', at: ms(2), dur: 1800, result: () => `${this.summary(ver).attributes.mapped} / ${this.summary(ver).attributes.total}` },
      {
        id: 'find_joins', at: ms(3), dur: 1800, result: () => `${s.relations.length} 条`,
        effect: () => {
          for (const r of AI_RELATIONS) if (targets.includes(r.source) && !s.relations.some((x) => x.source === r.source && x.label === r.label)) s.relations.push(clone(r));
          s.rev += 1;
          this.onChange('mapping.updated');
        },
      },
      { id: 'test', at: ms(4), dur: 1800, result: () => `${s.objects.filter((o) => o.tables.length).length} 个对象 · 通过` },
    ], onDone);
  }

  private runGraphJob(job: Job, c: Connector, onDone: () => void): void {
    const ms = (i: number) => 300 + i * 900;
    const add = (items: GraphMappingItem[]) => {
      let g = this.graph.find((x) => x.connector_id === c.id);
      if (!g) {
        g = { connector_id: c.id, items: [] };
        this.graph.push(g);
      }
      g.items.push(...items);
      this.onChange('mapping.updated');
    };
    this.steps(job, [
      { id: 'read_schema', at: ms(0), dur: 700, result: () => '4 种节点 · 3 种关系' },
      {
        id: 'map_objects', at: ms(1), dur: 700, result: () => '管段、阀门',
        effect: () => add([{ object: '一次网', part: '管段', target: '(:Pipe)', kind: 'node', confidence: 0.93 }, { object: '分段阀', target: '(:Valve)', kind: 'node', confidence: 0.95 }]),
      },
      {
        id: 'find_joins', at: ms(2), dur: 700, result: () => '连接',
        effect: () => add([{ object: '一次网', part: '连接', target: '[:CONNECTS]', kind: 'relationship', confidence: 0.9 }]),
      },
      {
        id: 'test', at: ms(3), dur: 700, result: () => '3 号站周边 · 12 段管段',
        effect: () => {
          c.used_by = [{ package_id: D.PID, name: D.PKG_NAME, objects_mapped: 3 }];
        },
      },
    ], onDone);
  }
}

function opKey(op: MappingOp): string {
  if (op.op === 'set_join') return `join|${op.object}|${op.table}`;
  if (op.op === 'remove') return `remove|${op.object}`;
  const attr = 'attribute' in op ? op.attribute ?? '' : '';
  const table = 'table' in op ? op.table ?? '' : '';
  return `attr|${op.object}|${attr || table}`;
}

function describeOp(op: MappingOp): string {
  if (op.op === 'confirm') return `确认了${op.object}${op.attribute ? ` · ${op.attribute}` : ''}`;
  if (op.op === 'set_attribute') return `给${op.object} · ${op.attribute}指定了 ${op.table}.${op.column}`;
  return `改了${op.object}`;
}

// contracts §4.2: filling a gap or confirming goes to the current set, changing a value goes to the draft
export function classify(objects: MappingObject[], op: MappingOp): 'current' | 'draft' {
  const o = objects.find((x) => x.key === op.object);
  if (!o) return 'draft';
  if (op.op === 'confirm') return 'current';
  if (op.op === 'set_attribute') {
    const a = o.attributes.find((x) => x.key === op.attribute);
    if (!a || !a.column || a.status === 'missing') return 'current';
    return a.table === op.table && a.column === op.column ? 'current' : 'draft';
  }
  return 'draft';
}

export function applyOp(objects: MappingObject[], op: MappingOp, asDraft: boolean): void {
  const o = objects.find((x) => x.key === op.object);
  if (!o) return;
  const mark = <T extends { draft?: boolean }>(v: T) => {
    if (asDraft) v.draft = true;
  };
  if (op.op === 'set_join') {
    const t = o.tables.find((x) => x.name === op.table);
    if (!t?.join) return;
    const cand = t.join.candidates?.find((c) => c.from.join() === op.join.from.join() && c.to.join() === op.join.to.join());
    const prev = { from: t.join.from, to: t.join.to, confidence: t.join.confidence };
    t.join = { ...t.join, from: op.join.from, to: op.join.to, status: 'manual', label: cand?.label, confidence: cand?.confidence };
    if (cand) t.join.candidates = [{ ...prev, label: undefined }, ...(t.join.candidates ?? []).filter((c) => c !== cand)];
    mark(t);
  } else if (op.op === 'set_attribute') {
    const a = o.attributes.find((x) => x.key === op.attribute);
    if (!a) return;
    const same = a.table === op.table && a.column === op.column;
    Object.assign(a, { table: op.table, column: op.column, status: same ? 'confirmed' : 'manual' });
    mark(a);
  } else if (op.op === 'confirm') {
    if (op.attribute) {
      const a = o.attributes.find((x) => x.key === op.attribute);
      if (a) a.status = 'confirmed';
    } else if (op.table) {
      const t = o.tables.find((x) => x.name === op.table);
      if (t?.join) t.join.status = 'confirmed';
    }
  } else if (op.op === 'skip') {
    const a = o.attributes.find((x) => x.key === op.attribute);
    if (!a) return;
    Object.assign(a, { table: null, column: null, status: 'skipped' });
    mark(a);
  } else if (op.op === 'remove') {
    o.tables = [];
    o.connector_id = null;
  }
}

function trialResult(o: MappingObject): TestResult {
  if (o.key === '补水泵') {
    const mf = o.tables.find((t) => t.name === 'makeup_flow');
    const byStation = mf?.join?.from.includes('pump_spec.station_no') ?? false;
    const base: [string, string, string, string[]][] = [['P-07', 'BZ-80', '运行', ['6.2', '0.0', '6.4']], ['P-08', 'BZ-80', '停止', ['0.0', '6.2', '6.4']], ['P-09', 'BZ-100', '运行', ['6.4', '6.2', '0.0']]];
    const rows = base.flatMap(([id, model, state, flows]) => (byStation ? flows : flows.slice(0, 1)).map((f) => ({ 泵编号: id, 型号: model, 状态: state, 补水量: f })));
    const columns = [{ name: '泵编号', table: 'pump_spec' }, { name: '型号', table: 'pump_spec' }, { name: '状态', table: 'pump_status' }, { name: '补水量', table: 'makeup_flow' }];
    return {
      object: o.key, ok: !byStation, rows, row_count: rows.length, columns, elapsed_ms: 28, query_id: 'q_demo0001',
      problems: byStation ? [{ kind: 'fanout', detail: '3 台泵对出 9 行，每台重复 3 次' }] : [],
      summary: byStation ? undefined : '3 台泵各 1 行，三张表拼进同一行',
    };
  }
  const counts: Record<string, number> = { 一次网: 1, 换热站: 1, 补水箱: 2, 定压点: 1, 调度中心: 1 };
  const n = counts[o.key] ?? 1;
  const cols = o.attributes.filter((a) => a.column).map((a) => ({ name: a.key, table: a.table ?? undefined }));
  const rows = Array.from({ length: n }, (_, i) => Object.fromEntries(cols.map((c) => [c.name, `${c.name}-${i + 1}`])));
  return { object: o.key, ok: true, rows, row_count: n, columns: cols, elapsed_ms: 12, query_id: `q_${o.key}` };
}
