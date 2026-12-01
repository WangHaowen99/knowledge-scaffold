// Typed calls for the parts of ontology-package/v1 and ontology-data/v1 the page uses.

import type {
  Access, Autofill, Connector, ConnectorSchema, ConnectorTest, ConnectorType, Diff, EntryDetail, Evaluation,
  Failure, FileNode, Graph, Lineage, LineageDetail, Mapping, MappingOp, MappingPatchResult, MappingTest,
  Optimization, OptimizationRecord, Overview, PackageDetail, PackageSettings, PackageSummary, RsiStatus, Sample, SearchHit, VersionInfo,
} from './types.ts';
import type { ApiRequest, Method, Query, Service, StreamHandlers, Transport } from './transport.ts';
import { ApiError, asList, toApiError } from './transport.ts';

/**
 * A path segment as the plugin protocol wants it: as it is (the plugin backend encodes it when it forwards),
 * never one that would leave its segment. Percent-encoding here is refused there (「path 不能带 % 转义」).
 */
export function seg(value: string): string {
  if (!value || value === '.' || value === '..' || /[/?#%\\\u0000-\u001f\u007f]/.test(value)) {
    throw new ApiError('bad_request', `不合法的标识：${value}`, 400);
  }
  return value;
}

export type Raw = { body: unknown; headers: Record<string, string | undefined> };

export class Api {
  readonly transport: Transport;

  constructor(transport: Transport) {
    this.transport = transport;
  }

  async raw(service: Service, method: Method, path: string, opts: { query?: Query; body?: unknown; ifMatch?: string } = {}): Promise<Raw> {
    const req: ApiRequest = { service, method, path };
    if (opts.query) req.query = opts.query;
    if (opts.body !== undefined) req.body = opts.body;
    if (opts.ifMatch) req.if_match = opts.ifMatch;
    const res = await this.transport.request(req);
    if (res.status < 200 || res.status >= 300) throw toApiError(res);
    return { body: res.body, headers: res.headers ?? {} };
  }

  private async get<T>(service: Service, path: string, query?: Query): Promise<T> {
    return (await this.raw(service, 'GET', path, { query })).body as T;
  }

  private async send<T>(service: Service, method: Method, path: string, body?: unknown, ifMatch?: string): Promise<T> {
    return (await this.raw(service, method, path, { body, ifMatch })).body as T;
  }

  // ---------- onto-hub: ontology-package/v1 ----------
  private ver(pid: string, ver: string): string {
    return `/v1/packages/${seg(pid)}/versions/${seg(ver)}`;
  }

  async packages(): Promise<PackageSummary[]> {
    return asList<PackageSummary>(await this.get('hub', '/v1/packages', { limit: 200 }));
  }
  package(pid: string): Promise<PackageDetail> {
    return this.get('hub', `/v1/packages/${seg(pid)}`);
  }
  async versions(pid: string): Promise<VersionInfo[]> {
    return asList<VersionInfo>(await this.get('hub', `/v1/packages/${seg(pid)}/versions`, { limit: 200 }));
  }
  overview(pid: string, ver: string): Promise<Overview> {
    return this.get('hub', `${this.ver(pid, ver)}/overview`);
  }
  graph(pid: string, ver: string, center: string | null, mode: 'two_hop' | 'all'): Promise<Graph> {
    return this.get('hub', `${this.ver(pid, ver)}/graph`, { center: center ?? undefined, mode });
  }
  entry(pid: string, ver: string, entryId: string): Promise<EntryDetail> {
    return this.get('hub', `${this.ver(pid, ver)}/entries/${seg(entryId)}`);
  }
  async files(pid: string, ver: string): Promise<FileNode[]> {
    return asList<FileNode>(await this.get('hub', `${this.ver(pid, ver)}/files`));
  }
  async file(pid: string, ver: string, path: string): Promise<{ text: string; entryId: string | null }> {
    const filePath = path.split('/').map(seg).join('/');
    const r = await this.raw('hub', 'GET', `${this.ver(pid, ver)}/files/${filePath}`);
    const entryId = r.headers['x-entry-id'] ?? r.headers['X-Entry-Id'] ?? null;
    return { text: typeof r.body === 'string' ? r.body : JSON.stringify(r.body, null, 2), entryId };
  }
  async search(pid: string, ver: string, q: string): Promise<SearchHit[]> {
    return asList<SearchHit>(await this.get('hub', `${this.ver(pid, ver)}/search`, { q }));
  }
  lineage(pid: string, ver: string, source?: string | null): Promise<Lineage> {
    return this.get('hub', `${this.ver(pid, ver)}/lineage`, { filter: 'all', source: source ?? undefined });
  }
  lineageEntry(pid: string, ver: string, entryId: string): Promise<LineageDetail> {
    return this.get('hub', `${this.ver(pid, ver)}/lineage/entries/${seg(entryId)}`);
  }
  diff(pid: string, ver: string, against?: string): Promise<Diff> {
    return this.get('hub', `${this.ver(pid, ver)}/diff`, { against });
  }
  requestProvenance(pid: string, ver: string, entryId: string): Promise<{ request_id: string; state: string }> {
    return this.send('hub', 'POST', `/v1/packages/${seg(pid)}/requests`, { kind: 'add_provenance', entry_id: entryId, version: ver });
  }
  access(pid: string): Promise<Access> {
    return this.get('hub', `/v1/packages/${seg(pid)}/access`);
  }
  putAccess(pid: string, access: Access): Promise<Access> {
    return this.send('hub', 'PUT', `/v1/packages/${seg(pid)}/access`, access);
  }
  settings(pid: string): Promise<PackageSettings> {
    return this.get('hub', `/v1/packages/${seg(pid)}/settings`);
  }
  putSettings(pid: string, settings: PackageSettings): Promise<PackageSettings> {
    return this.send('hub', 'PUT', `/v1/packages/${seg(pid)}/settings`, settings);
  }
  deletePackage(pid: string): Promise<unknown> {
    return this.send('hub', 'DELETE', `/v1/packages/${seg(pid)}`);
  }
  async evaluations(pid: string, ver: string): Promise<Evaluation[]> {
    return asList<Evaluation>(await this.get('hub', `${this.ver(pid, ver)}/evaluations`));
  }
  async failures(evaluationId: string): Promise<Failure[]> {
    return asList<Failure>(await this.get('hub', `/v1/evaluations/${seg(evaluationId)}/failures`));
  }
  optimize(pid: string, ver: string, evaluationId: string): Promise<Optimization> {
    return this.send('hub', 'POST', `/v1/packages/${seg(pid)}/optimizations`, { version: ver, evaluation_id: evaluationId });
  }
  // two steps (§9): onto-hub routes the failures and prepares the RSI task, the plugin starts it in Swarm
  rsiStart(rsi: NonNullable<Optimization['rsi']>): Promise<{ task_id: string }> {
    return this.transport.call('rsi_start', rsi as unknown as Record<string, unknown>);
  }
  async optimizations(pid: string, ver: string): Promise<OptimizationRecord[]> {
    return asList<OptimizationRecord>(await this.get('hub', `/v1/packages/${seg(pid)}/optimizations`, { version: ver }));
  }
  rsiStatus(taskId: string): Promise<RsiStatus> {
    return this.transport.call('rsi_status', { task_id: taskId });
  }
  rsiAdopt(taskId: string, pid: string): Promise<unknown> {
    return this.transport.call('rsi_adopt', { task_id: taskId, package_id: pid });
  }
  whoami(): Promise<{ user: string; name?: string; roles?: string[] }> {
    return this.transport.call('whoami', {});
  }
  packageEvents(pid: string, on: StreamHandlers): () => void {
    return this.transport.subscribe({ service: 'hub', path: '/v1/events', query: { package: pid } }, on);
  }

  // ---------- onto-data: ontology-data/v1 ----------
  async connectorTypes(): Promise<ConnectorType[]> {
    return asList<ConnectorType>(await this.get('data', '/v1/connector-types'));
  }
  async connectors(): Promise<Connector[]> {
    return asList<Connector>(await this.get('data', '/v1/connectors'));
  }
  createConnector(body: { name: string; type: string; config: Record<string, unknown>; secrets: Record<string, string> }): Promise<Connector> {
    return this.send('data', 'POST', '/v1/connectors', body);
  }
  updateConnector(cid: string, body: { name?: string; config?: Record<string, unknown>; secrets?: Record<string, string> }): Promise<Connector> {
    return this.send('data', 'PATCH', `/v1/connectors/${seg(cid)}`, body);
  }
  testConnector(body: { type: string; config: Record<string, unknown>; secrets?: Record<string, string>; connector_id?: string }): Promise<ConnectorTest> {
    return this.send('data', 'POST', '/v1/connectors/test', body);
  }
  autofill(body: { type?: string; text: string; attachment?: { name: string; content: string } }): Promise<Autofill> {
    return this.send('data', 'POST', '/v1/connectors/autofill', body);
  }
  schema(cid: string): Promise<ConnectorSchema> {
    return this.get('data', `/v1/connectors/${seg(cid)}/schema`);
  }
  sample(cid: string, table: string, columns: string[], limit = 5): Promise<Sample> {
    return this.get('data', `/v1/connectors/${seg(cid)}/tables/${seg(table)}/sample`, { columns: columns.join(','), limit });
  }
  mapping(pid: string, ver: string): Promise<Mapping> {
    return this.get('data', `${this.ver(pid, ver)}/mapping`);
  }
  autoMap(pid: string, ver: string, body: { connector_id?: string; objects?: string[] }): Promise<{ job_id: string }> {
    return this.send('data', 'POST', `${this.ver(pid, ver)}/mapping/auto`, body);
  }
  jobEvents(jobId: string, on: StreamHandlers, after?: number): () => void {
    return this.transport.subscribe({ service: 'data', path: `/v1/jobs/${seg(jobId)}/events`, after }, on);
  }
  patchMapping(pid: string, ver: string, rev: number, ops: MappingOp[]): Promise<MappingPatchResult> {
    return this.send('data', 'PATCH', `${this.ver(pid, ver)}/mapping`, { ops }, String(rev));
  }
  discardDraft(pid: string): Promise<unknown> {
    return this.send('data', 'DELETE', `/v1/packages/${seg(pid)}/mapping/draft`);
  }
  publishDraft(pid: string): Promise<{ version: string }> {
    return this.send('data', 'POST', `/v1/packages/${seg(pid)}/mapping/draft/publish`);
  }
  testMapping(pid: string, ver: string, body: { object?: string; sample?: { filters?: Record<string, unknown> }; use_draft: boolean }): Promise<MappingTest> {
    return this.send('data', 'POST', `${this.ver(pid, ver)}/mapping/test`, body);
  }
}
