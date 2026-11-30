// ?mock=1: an in-memory stand-in for the plugin backend, onto-hub and onto-data,
// answering the same paths and shapes as the two contracts. Scenes preset the
// state reached later in the walkthrough:
//   scene=rev    AI configuration done, fixes made, revision 1.3.1 published
//   scene=bound  rev + the graph connector con_000000000002 saved, its auto-mapping job_0001 running

import type { ApiRequest, ApiResponse, StreamHandlers, Subscription, Transport } from '../api/transport.ts';
import type { MappingOp, PackageSummary } from '../api/types.ts';
import { nextRevision } from '../logic/format.ts';
import * as D from './data.ts';
import { CONNECTOR_TYPES, DataState } from './dataSide.ts';
import { HubState } from './hub.ts';

type Ctx = { m: RegExpExecArray; q: Record<string, string>; body: unknown; ifMatch?: string };
type Handler = (c: Ctx) => ApiResponse;
type HubEvent = { seq: number; event: string; data: { package_id: string; [k: string]: unknown } };

const ok = (body: unknown, headers?: Record<string, string>): ApiResponse => ({ status: 200, body, headers });
const notFound = (what = '找不到'): ApiResponse => ({ status: 404, body: { error: { code: 'not_found', message: what } } });
const PKG = '/v1/packages/([^/]+)';
const VER = `${PKG}/versions/([^/]+)`;

export class MockBackend implements Transport {
  hub = new HubState();
  data = new DataState();
  latency = 60;
  private rsiTasks: { id: string; version: string; rsi: { task_id: string; adopted: boolean } }[] = [];
  private routes: { method: string; service: string; re: RegExp; h: Handler }[] = [];
  private hubEvents: HubEvent[] = [];
  private hubListeners = new Set<(e: HubEvent) => void>();

  constructor() {
    this.data.onChange = (kind) => this.emitHub(kind, {});
    this.install();
  }

  // ---------- Transport ----------
  request(req: ApiRequest): Promise<ApiResponse> {
    const res = this.handle(req);
    return new Promise((resolve) => setTimeout(() => resolve(JSON.parse(JSON.stringify(res)) as ApiResponse), this.latency));
  }

  call<T>(method: string, params: Record<string, unknown>): Promise<T> {
    let result: unknown = null;
    if (method === 'whoami') result = { user: D.ME.id, name: D.ME.name, roles: [] };
    else if (method === 'rsi_start') {
      result = { task_id: `rsi_${String(params.name ?? '').length.toString().padStart(4, '0')}` };
      this.rsiTasks.push({ id: `opt_${this.rsiTasks.length + 1}`, version: String((params.package as { version?: string })?.version ?? ''), rsi: { task_id: (result as { task_id: string }).task_id, adopted: false } });
    } else if (method === 'rsi_status') result = { task_id: params.task_id, state: 'completed', iteration: 3, max_iterations: 3, best_score: 0.92, baseline: 0.88 };
    else if (method === 'rsi_adopt') {
      for (const r of this.rsiTasks) if (r.rsi.task_id === params.task_id) r.rsi.adopted = true;
      result = { text: '…' };
    }
    return new Promise((resolve) => setTimeout(() => resolve(result as T), this.latency));
  }

  subscribe(sub: Subscription, on: StreamHandlers): () => void {
    const after = sub.after ?? 0;
    const job = /^\/v1\/jobs\/([^/]+)\/events$/.exec(sub.path);
    if (sub.service === 'data' && job) {
      const j = this.data.jobs.get(decodeURIComponent(job[1]));
      if (!j) {
        setTimeout(() => on.error?.('not_found', '找不到这个作业'), 0);
        return () => undefined;
      }
      let live = true;
      const listener = (e: { seq: number; event: string; data: unknown } | null) => {
        if (!live) return;
        if (e) on.event(e.seq, e.event, e.data);
        else on.end?.();
      };
      setTimeout(() => {
        if (!live) return;
        for (const e of j.events) if (e.seq > after) on.event(e.seq, e.event, e.data);
        if (j.ended) on.end?.();
        else j.listeners.add(listener);
      }, 0);
      return () => {
        live = false;
        j.listeners.delete(listener);
      };
    }
    if (sub.service === 'hub' && sub.path === '/v1/events') {
      const pkg = sub.query?.package;
      const listener = (e: HubEvent) => {
        if (!pkg || e.data.package_id === pkg) on.event(e.seq, e.event, e.data);
      };
      for (const e of this.hubEvents) if (e.seq > after) listener(e);
      this.hubListeners.add(listener);
      return () => this.hubListeners.delete(listener);
    }
    setTimeout(() => on.error?.('forbidden', '不允许订阅这个路径'), 0);
    return () => undefined;
  }

  private emitHub(event: string, extra: Record<string, unknown>): void {
    const e: HubEvent = { seq: this.hubEvents.length + 1, event, data: { package_id: D.PID, ...extra } };
    this.hubEvents.push(e);
    for (const l of this.hubListeners) l(e);
  }

  // ---------- routing ----------
  private on(service: string, method: string, pattern: string, h: Handler): void {
    this.routes.push({ service, method, re: new RegExp(`^${pattern}$`), h });
  }

  handle(req: ApiRequest): ApiResponse {
    const q: Record<string, string> = {};
    for (const [k, v] of Object.entries(req.query ?? {})) if (v !== undefined && v !== null) q[k] = String(v);
    for (const r of this.routes) {
      if (r.service !== req.service || r.method !== req.method) continue;
      const m = r.re.exec(req.path);
      if (!m) continue;
      for (let i = 1; i < m.length; i += 1) m[i] = decodeURIComponent(m[i]);
      return r.h({ m, q, body: req.body, ifMatch: req.if_match });
    }
    return { status: 403, body: { error: { code: 'forbidden', message: `不允许的路径 ${req.method} ${req.path}` } } };
  }

  private summary(): PackageSummary {
    const versions = this.hub.versions;
    return {
      id: D.PID, name: D.PKG_NAME, description: '一次网、换热站和补水系统的对象、操作与规则', status: 'published',
      current_version: this.hub.current, latest_version: versions[0].version, versions_count: versions.length,
      counts: { ...D.COUNTS }, building: null, extends: null, access: { role: 'owner' },
    };
  }

  private packages(): PackageSummary[] {
    const all = [this.summary(), ...D.OTHER_PACKAGES.map((p) => JSON.parse(JSON.stringify(p)) as PackageSummary)];
    return all.filter((p) => !this.hub.deleted.has(p.id));
  }

  private known(pid: string, ver?: string): boolean {
    if (pid !== D.PID || this.hub.deleted.has(pid)) return false;
    return !ver || this.hub.versions.some((v) => v.version === ver);
  }

  private install(): void {
    const H = this.hub;
    const Dt = this.data;
    // ----- hub -----
    this.on('hub', 'GET', '/v1/packages', () => {
      const items = this.packages();
      return ok({ items, total: items.length });
    });
    this.on('hub', 'GET', PKG, ({ m }) => {
      const p = this.packages().find((x) => x.id === m[1]);
      return p ? ok({ ...p, settings: m[1] === D.PID ? H.settings : undefined }) : notFound('找不到这个本体包');
    });
    this.on('hub', 'DELETE', PKG, ({ m }) => {
      if (m[1] === D.PID) return { status: 409, body: { error: { code: 'conflict', message: '有会话锁定了版本', detail: { locked_sessions: 1 } } } };
      H.deleted.add(m[1]);
      return ok({ deleted: true });
    });
    this.on('hub', 'GET', `${PKG}/versions`, ({ m }) => {
      if (!this.known(m[1])) return ok({ items: [], total: 0 });
      const items = H.versions.map((v) => H.versionInfo(v, Dt));
      return ok({ items, total: items.length });
    });
    this.on('hub', 'GET', VER, ({ m }) => {
      const v = H.versions.find((x) => x.version === m[2]);
      return v && this.known(m[1]) ? ok(H.versionInfo(v, Dt)) : notFound('找不到这个版本');
    });
    this.on('hub', 'GET', `${VER}/overview`, ({ m }) => (this.known(m[1], m[2]) ? ok(H.overview(m[2], Dt)) : notFound()));
    this.on('hub', 'GET', `${VER}/graph`, ({ m, q }) => (this.known(m[1], m[2]) ? ok(H.graph(q.center ?? null, q.mode ?? 'two_hop')) : notFound()));
    this.on('hub', 'GET', `${VER}/entries/(.+)`, ({ m }) => {
      const d = this.known(m[1], m[2]) ? H.entryDetail(m[3], m[2], Dt) : null;
      return d ? ok(d) : notFound('找不到这个条目');
    });
    this.on('hub', 'GET', `${VER}/files`, ({ m }) => (this.known(m[1], m[2]) ? ok({ items: H.files(), total: H.files().length }) : notFound()));
    this.on('hub', 'GET', `${VER}/files/(.+)`, ({ m }) => {
      const text = this.known(m[1], m[2]) ? H.fileText(m[3], Dt, m[2]) : null;
      if (text === null) return notFound('找不到这个文件');
      const e = H.entries.find((x) => x.path === m[3]);
      return ok(text, e ? { 'x-entry-id': e.id } : {});
    });
    this.on('hub', 'GET', `${VER}/search`, ({ q }) => {
      const items = H.search(q.q ?? '');
      return ok({ items, total: items.length });
    });
    this.on('hub', 'GET', `${VER}/lineage`, ({ m, q }) => (this.known(m[1], m[2]) ? ok(H.lineage(q.source ?? null, Dt, m[2])) : notFound()));
    this.on('hub', 'GET', `${VER}/lineage/entries/(.+)`, ({ m }) => {
      const d = H.lineageEntry(m[3]);
      return d ? ok(d) : notFound('找不到这个条目');
    });
    this.on('hub', 'GET', `${VER}/diff`, ({ m }) => ok(H.diff(m[2])));
    this.on('hub', 'POST', `${PKG}/requests`, () => {
      H.requests += 1;
      return { status: 201, body: { request_id: `req_${String(H.requests).padStart(4, '0')}`, state: 'queued' } };
    });
    this.on('hub', 'GET', `${PKG}/access`, () => ok(H.access));
    this.on('hub', 'PUT', `${PKG}/access`, ({ body }) => {
      H.access = body as typeof H.access;
      return ok(H.access);
    });
    this.on('hub', 'GET', `${PKG}/settings`, () => ok(H.settings));
    this.on('hub', 'PUT', `${PKG}/settings`, ({ body }) => {
      const next = body as typeof H.settings;
      const imported = next.eval?.set?.cases;
      H.settings = {
        default_version: next.default_version ?? H.settings.default_version,
        eval: {
          set_id: imported ? `set_hs_${String(imported.length).padStart(2, '0')}` : next.eval?.set_id ?? H.settings.eval.set_id,
          cases: imported ? imported.length : H.settings.eval.cases,
          auto_before_publish: next.eval?.auto_before_publish ?? H.settings.eval.auto_before_publish,
        },
      };
      if (H.settings.default_version && H.settings.default_version !== H.current) {
        H.current = H.settings.default_version;
        this.emitHub('package.updated', {});
      }
      return ok(H.settings);
    });
    this.on('hub', 'GET', `${VER}/evaluations`, ({ m }) => {
      const items = H.evaluations(m[2]);
      return ok({ items, total: items.length });
    });
    this.on('hub', 'GET', '/v1/evaluations/([^/]+)/failures', () => ok({ items: H.failures(), total: H.failures().length }));
    this.on('hub', 'GET', `${PKG}/optimizations`, ({ q }) => {
      const items = this.rsiTasks.filter((r) => !q.version || r.version === q.version).slice().reverse();
      return ok({ items, total: items.length });
    });
    this.on('hub', 'POST', `${PKG}/optimizations`, ({ body }) => {
      const b = body as { version?: string; evaluation_id?: string };
      if (!b.evaluation_id) return { status: 400, body: { error: { code: 'bad_request', message: '缺少 evaluation_id' } } };
      const failures = H.failures();
      const modeling = failures.filter((f) => f.category === 'knowledge').length;
      const mapping = failures.filter((f) => f.category === 'data').length;
      const cases = Array.from({ length: 36 }, (_, i) => ({ case_id: `c${String(i + 1).padStart(2, '0')}`, input: `合成题目 ${i + 1}`, reference: { answer: '—' } }));
      return ok({
        routed: { modeling, mapping },
        rsi: { name: `消费智能体 × ${D.PKG_NAME} · ${cases.length} 题`, target_agent: 'kb-consumer', package: { id: D.PID, version: b.version }, dataset: { cases } },
      });
    });
    // ----- data -----
    this.on('data', 'GET', '/v1/connector-types', () => ok({ items: CONNECTOR_TYPES, total: CONNECTOR_TYPES.length }));
    this.on('data', 'GET', '/v1/connectors', () => ok({ items: Dt.connectors, total: Dt.connectors.length }));
    this.on('data', 'POST', '/v1/connectors', ({ body }) => {
      const b = body as { name: string; type: string; config: Record<string, unknown> };
      if (!b?.name || !b.type) return { status: 400, body: { error: { code: 'bad_request', message: '缺少名字或类型' } } };
      return { status: 201, body: Dt.createConnector(b) };
    });
    this.on('data', 'PATCH', '/v1/connectors/([^/]+)', ({ m, body }) => {
      const c = Dt.connectors.find((x) => x.id === m[1]);
      if (!c) return notFound('找不到这个连接器');
      const b = body as { name?: string; config?: Record<string, unknown> };
      if (b.name) c.name = b.name;
      if (b.config) c.config = b.config;
      return ok(c);
    });
    this.on('data', 'POST', '/v1/connectors/test', ({ body }) => ok(Dt.test(body as Parameters<DataState['test']>[0])));
    this.on('data', 'POST', '/v1/connectors/autofill', ({ body }) => ok(Dt.autofill(body as Parameters<DataState['autofill']>[0])));
    this.on('data', 'GET', '/v1/connectors/([^/]+)/schema', ({ m }) => {
      const s = Dt.schema(m[1]);
      return s ? ok(s) : notFound('找不到这个连接器');
    });
    this.on('data', 'GET', '/v1/connectors/([^/]+)/tables/([^/]+)/sample', ({ m, q }) => {
      const cols = (q.columns ?? '').split(',').filter(Boolean);
      const rows = m[2] === 'pump_spec' ? D.PUMP_SAMPLE.map((r) => Object.fromEntries(Object.entries(r).filter(([k]) => !cols.length || cols.includes(k)))) : [];
      return ok({ columns: cols, rows: rows.slice(0, Number(q.limit ?? 5)) });
    });
    this.on('data', 'GET', `${VER}/mapping`, ({ m }) => (this.known(m[1], m[2]) ? ok(Dt.mapping(m[1], m[2])) : notFound()));
    this.on('data', 'GET', `${VER}/mapping/summary`, ({ m }) => ok(Dt.summary(m[2])));
    this.on('data', 'PATCH', `${VER}/mapping`, ({ m, body, ifMatch }) => {
      const r = Dt.patch(m[2], ifMatch, (body as { ops: MappingOp[] }).ops ?? []);
      return { status: r.status, body: r.body };
    });
    this.on('data', 'POST', `${VER}/mapping/auto`, ({ m, body }) => ok({ job_id: Dt.startAuto(m[2], (body ?? {}) as { connector_id?: string }, () => this.emitHub('mapping.updated', {})) }));
    this.on('data', 'POST', `${VER}/mapping/test`, ({ m, body }) => ok(Dt.testMapping(m[2], (body ?? {}) as { object?: string })));
    this.on('data', 'DELETE', `${PKG}/mapping/draft`, () => {
      Dt.discard();
      return ok({ discarded: true });
    });
    this.on('data', 'POST', `${PKG}/mapping/draft/publish`, () => {
      const parent = Dt.draft?.version ?? H.current;
      const nv = Dt.publish(nextRevision);
      if (!nv) return { status: 409, body: { error: { code: 'conflict', message: '没有草稿' } } };
      H.versions.unshift({ version: nv, kind: 'revision', parent, created_at: Dt.clock() });
      H.current = nv;
      H.settings = { ...H.settings, default_version: nv };
      this.emitHub('version.created', { version: nv });
      return ok({ version: nv });
    });
  }

  // ---------- scenes ----------
  applyScene(scene: string | null): void {
    if (scene !== 'rev' && scene !== 'bound') return;
    const Dt = this.data;
    const timer = Dt.timer;
    const pending: (() => void)[] = [];
    Dt.timer = (fn) => {
      pending.push(fn);
    };
    Dt.startAuto('1.3.0', {}, () => undefined);
    while (pending.length) (pending.shift() as () => void)();
    Dt.timer = timer;
    this.handle({ service: 'data', method: 'PATCH', path: `/v1/packages/${D.PID}/versions/1.3.0/mapping`, body: { ops: [
      { op: 'set_join', object: '补水泵', table: 'makeup_flow', join: { from: ['pump_spec.pump_id'], to: ['makeup_flow.pump_no'] } },
      { op: 'confirm', object: '补水泵', attribute: '额定流量' },
      { op: 'skip', object: '调度中心', attribute: '值班电话' },
    ] } });
    this.handle({ service: 'data', method: 'POST', path: `/v1/packages/${D.PID}/mapping/draft/publish` });
    Dt.clearJobs();
    if (scene === 'bound') {
      const c = Dt.createConnector({ name: '管网图谱', type: 'neo4j', config: { uri: 'bolt://graph.example.com:7687', database: 'pipenet', username: 'reader', readonly: true } });
      Dt.startAuto('1.3.1', { connector_id: c.id }, () => this.emitHub('mapping.updated', {}));
    }
    this.hubEvents = [];
  }
}
