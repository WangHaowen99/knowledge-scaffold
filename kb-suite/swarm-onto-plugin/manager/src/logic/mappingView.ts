// Read-only views over a mapping set (ontology-data/v1 §4.1) for the data source tab.

import type {
  Connector, ConnectorSchema, DataSuggestion, Mapping, MappingAttribute, MappingObject, MappingStatus, MappingTable, TestResult,
} from '../api/types.ts';

export type Badge = { cls: 'bd0' | 'bdo' | 'bdw' | 'bdx'; text: string };

const HUMAN: MappingStatus[] = ['confirmed', 'manual', 'skipped'];

export function isConfigured(o: MappingObject): boolean {
  return o.tables.length > 0;
}

function isMapped(a: MappingAttribute): boolean {
  return Boolean(a.column) && a.status !== 'missing' && a.status !== 'skipped';
}

export function pendingCount(o: MappingObject): number {
  const joins = o.tables.filter((t) => t.join?.status === 'pending').length;
  return joins + o.attributes.filter((a) => a.status === 'pending').length;
}

export function objectBadge(o: MappingObject): Badge {
  if (!isConfigured(o)) return { cls: 'bd0', text: '未配置' };
  const pending = pendingCount(o);
  if (pending) return { cls: 'bdw', text: `${pending} 处待确认` };
  const missing = o.attributes.filter((a) => a.status === 'missing').length;
  if (missing) return { cls: 'bdx', text: `${missing} 个没有字段` };
  const mapped = o.attributes.filter(isMapped).length;
  const skipped = o.attributes.filter((a) => a.status === 'skipped').length;
  const total = o.attributes.length;
  return { cls: 'bdo', text: skipped ? `${mapped} / ${total} · ${skipped} 不接` : `${mapped} / ${total}` };
}

// table colour tags t1..t4 by first appearance, the rest share t5
export function tableTags(m: Mapping): Map<string, number> {
  const tags = new Map<string, number>();
  for (const o of m.objects) {
    for (const t of o.tables) if (!tags.has(t.name)) tags.set(t.name, Math.min(5, tags.size + 1));
  }
  return tags;
}

export function tableLabel(m: Mapping, table: string, schema?: ConnectorSchema | null): string {
  for (const o of m.objects) {
    const t = o.tables.find((x) => x.name === table);
    if (t?.label) return t.label;
  }
  return schema?.tables?.find((t) => t.name === table)?.comment ?? table;
}

const col = (qualified: string) => qualified.split('.').pop() ?? qualified;

export function joinText(j: { from: string[]; to: string[] }): string {
  return `${j.from.map(col).join(', ')} = ${j.to.map(col).join(', ')}`;
}

export function relationText(j: { from: string[]; to: string[] }): string {
  return `${j.from.join(', ')} = ${j.to.join(', ')}`;
}

// the business name of a join key: "泵编号" for pump_spec.pump_id
export function joinLabel(m: Mapping, obj: MappingObject, j: { from: string[]; label?: string }): string {
  if (j.label) return j.label;
  const [table, column] = (j.from[0] ?? '').split('.');
  const own = obj.attributes.find((a) => a.table === table && a.column === column);
  if (own) return own.key;
  for (const o of m.objects) {
    const any = o.attributes.find((a) => a.column === column);
    if (any) return any.key;
  }
  return column ?? '';
}

export function scoreText(confidence: number | undefined): string {
  return confidence == null ? 'AI' : `AI ${confidence.toFixed(2)}`;
}

export function statusSource(status: MappingStatus, confidence?: number): { cls: 'ai' | 'man'; text: string } | null {
  if (HUMAN.includes(status)) return { cls: 'man', text: '人工' };
  if (status === 'auto' || status === 'pending') return { cls: 'ai', text: scoreText(confidence) };
  return null;
}

export type Issue = {
  object: string;
  kind: 'join' | 'attribute';
  key: string; // table name for joins, attribute key for attributes
  text: string;
  score: string;
  done: boolean;
  doneText: string;
  missing: boolean;
};

function joinIssue(m: Mapping, o: MappingObject, t: MappingTable): Issue | null {
  const j = t.join;
  if (!j) return null;
  const wasDoubtful = j.status === 'pending' || (HUMAN.includes(j.status ?? 'auto') && (j.candidates?.length ?? 0) > 0);
  if (!wasDoubtful) return null;
  const done = j.status !== 'pending';
  return {
    object: o.key, kind: 'join', key: t.name,
    text: `${o.key} · ${t.label ?? t.name}用什么连`,
    score: scoreText(j.confidence),
    done,
    doneText: j.status === 'confirmed' ? '已确认' : `改为${joinLabel(m, o, j)}`,
    missing: false,
  };
}

// AI had no answer: still missing, or settled by a person without any AI candidate to start from
function wasMissing(a: MappingAttribute): boolean {
  if (a.status === 'missing') return true;
  const settledByHand = a.status === 'skipped' || a.status === 'manual';
  return settledByHand && !a.candidates?.length && a.confidence == null;
}

function attributeIssue(o: MappingObject, a: MappingAttribute): Issue | null {
  const open = a.status === 'pending' || a.status === 'missing';
  const settledDoubt = HUMAN.includes(a.status) && (a.candidates?.length ?? 0) > 0;
  const missing = wasMissing(a);
  if (!open && !settledDoubt && !missing) return null;
  const doneText = a.status === 'confirmed' ? '已确认' : a.status === 'skipped' ? '不接数据' : `改为 ${a.column ?? ''}`;
  const base = { object: o.key, kind: 'attribute' as const, key: a.key, done: !open, doneText, missing };
  if (missing) return { ...base, text: `${o.key} · ${a.key}`, score: '库里没有' };
  return { ...base, text: `${o.key} · ${a.key}对哪个字段`, score: scoreText(a.confidence) };
}

// what AI was unsure about, and what a person has already settled
export function issues(m: Mapping): Issue[] {
  const out: Issue[] = [];
  for (const o of m.objects) {
    if (!isConfigured(o)) continue;
    for (const t of o.tables) {
      const i = joinIssue(m, o, t);
      if (i) out.push(i);
    }
    for (const a of o.attributes) {
      const i = attributeIssue(o, a);
      if (i) out.push(i);
    }
  }
  return out;
}

export function allConfigured(m: Mapping): boolean {
  return m.objects.length > 0 && m.objects.every(isConfigured);
}

export type DsGroup =
  | { kind: 'relational'; connectorId: string | null; name: string; typeLabel: string; status?: string; objects: MappingObject[] }
  | { kind: 'graph'; connectorId: string; name: string; typeLabel: string; status?: string; items: Mapping['graph'][number]['items'] }
  | { kind: 'suggestion'; suggestion: DataSuggestion; name: string; typeLabel: string };

const TYPE_LABEL: Record<string, string> = { postgresql: 'PostgreSQL', mysql: 'MySQL', sqlserver: 'SQL Server', neo4j: 'Neo4j' };
export function connectorTypeLabel(type: string | undefined): string {
  return (type && TYPE_LABEL[type]) || type || '';
}

// left column: one group per connector, unconfigured objects under the first database
export function dsGroups(m: Mapping, connectors: Connector[]): DsGroup[] {
  const byId = new Map(connectors.map((c) => [c.id, c]));
  const groups: DsGroup[] = [];
  const rel = new Map<string, Extract<DsGroup, { kind: 'relational' }>>();
  const unconfigured: MappingObject[] = [];
  for (const o of m.objects) {
    if (!o.connector_id || !isConfigured(o)) {
      unconfigured.push(o);
      continue;
    }
    let g = rel.get(o.connector_id);
    if (!g) {
      const c = byId.get(o.connector_id);
      g = { kind: 'relational', connectorId: o.connector_id, name: c?.name ?? o.connector_id, typeLabel: connectorTypeLabel(c?.type), status: c?.status, objects: [] };
      rel.set(o.connector_id, g);
      groups.push(g);
    }
    g.objects.push(o);
  }
  if (unconfigured.length) {
    const first = groups[0];
    if (first && first.kind === 'relational') first.objects.push(...unconfigured);
    else groups.push({ kind: 'relational', connectorId: null, name: '未绑定', typeLabel: '', objects: unconfigured });
  }
  for (const g of m.graph) {
    const c = byId.get(g.connector_id);
    groups.push({ kind: 'graph', connectorId: g.connector_id, name: c?.name ?? g.connector_id, typeLabel: connectorTypeLabel(c?.type), status: c?.status, items: g.items });
  }
  for (const s of m.suggestions ?? []) {
    const bound = groups.some((g) => g.kind === 'graph' && g.name === s.name);
    if (!bound) groups.push({ kind: 'suggestion', suggestion: s, name: s.name, typeLabel: connectorTypeLabel(s.type) });
  }
  return groups;
}

export function graphItemsLabel(items: { object: string }[]): string {
  const names: string[] = [];
  for (const it of items) if (!names.includes(it.object)) names.push(it.object);
  return names.join(' · ');
}

// tables shown in the overview map: the ones in use, then other tables of the database, at most `limit`
export function mapTables(m: Mapping, schema: ConnectorSchema | null, limit = 8): { name: string; used: boolean }[] {
  const used: string[] = [];
  for (const o of m.objects) for (const t of o.tables) if (!used.includes(t.name)) used.push(t.name);
  const out = used.map((name) => ({ name, used: true }));
  for (const t of schema?.tables ?? []) {
    if (out.length >= limit) break;
    if (!used.includes(t.name)) out.push({ name: t.name, used: false });
  }
  return out.slice(0, Math.max(limit, used.length));
}

// rows after the first one for the same identity value: what a fan-out looks like
export function fanoutRows(r: TestResult, identity: string | undefined): Set<number> {
  const bad = new Set<number>();
  if (!r.problems?.some((p) => p.kind === 'fanout')) return bad;
  const keyCol = identity && r.columns.some((c) => c.name === identity) ? identity : r.columns[0]?.name;
  if (!keyCol) return bad;
  const seen = new Set<string>();
  r.rows.forEach((row, i) => {
    const v = String(row[keyCol] ?? '');
    if (seen.has(v)) bad.add(i);
    seen.add(v);
  });
  return bad;
}


export function detailLine(t: MappingTable): string {
  const pick = t.pick === 'latest' ? '取最新一行' : '';
  return [t.grain, pick].filter(Boolean).join(' · ');
}
