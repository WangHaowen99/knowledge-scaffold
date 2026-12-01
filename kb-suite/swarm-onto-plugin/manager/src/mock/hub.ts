// In-memory onto-hub side of the mock (ontology-package/v1), built from data.ts.

import type {
  Diff, EntryDetail, EntryType, FileNode, Graph, GraphEdge, GraphNode, Lineage, LineageDetail, Overview, PackageSettings,
  Provenance, SearchHit, VersionInfo, Access, Evaluation, Failure,
} from '../api/types.ts';
import { TYPE_DIR } from '../logic/format.ts';
import * as D from './data.ts';
import type { DataState } from './dataSide.ts';

export type HubVersion = { version: string; kind: 'release' | 'revision'; parent: string | null; created_at: string };

export type Entry = {
  id: string;
  type: EntryType;
  key: string;
  title: string;
  path: string;
  summary: string;
  aliases: string[];
  uses: string[]; // object ids
  cites: D.Cite[];
};

function buildEntries(): Entry[] {
  const out: Entry[] = [];
  D.OBJECT_NAMES.forEach((name, i) => {
    const def = D.objectDef(name);
    const id = D.entryId('object', name);
    out.push({ id, type: 'object', key: name, title: name, path: `objects/${name}.md`, summary: def.summary, aliases: def.aliases, uses: [], cites: D.citesFor(id, i) });
  });
  D.ENTRIES.forEach((e, i) => {
    const id = D.entryId(e.type, e.title);
    const path = e.type === 'script' ? `scripts/${e.file}` : `${TYPE_DIR[e.type]}/${e.title}.md`;
    out.push({
      id, type: e.type, key: e.title, title: e.title, path, summary: e.summary, aliases: [],
      uses: e.type === 'script' ? [] : e.uses.map((u) => D.entryId('object', u)), cites: D.citesFor(id, i),
    });
  });
  return out;
}

const docById = new Map(D.DOCS.map((d) => [d.id, d]));

function provenance(c: D.Cite): Provenance {
  const doc = docById.get(c.doc);
  const kind = doc?.group === 'upload' ? 'upload' : doc?.group === 'table' ? 'table' : 'kb';
  const frag = c.page != null ? `#p:${c.page}` : '';
  return {
    anchor: `file:resource/others/${doc?.title ?? c.doc}${frag}`,
    quote: c.quote,
    doc: {
      kind, kb_id: kind === 'kb' ? D.KB.id : undefined, doc_id: c.doc, title: doc?.title ?? c.doc,
      kb_name: kind === 'kb' ? D.KB.name : undefined, folder: doc?.folder, page: c.page, locator: c.locator,
    },
    resolvable: true,
  };
}

function objectFile(e: Entry, data: DataState, ver: string): string {
  if (e.key === '补水泵') return D.MD_PUMP;
  if (e.key === '一次网') return D.MD_NET;
  const def = D.objectDef(e.key);
  const rels = D.RELATIONS.filter(([s, , t]) => s === e.key || t === e.key)
    .map(([s, l, t]) => `- ${s === e.key ? s : `[[${s}]]`} → ${l} → ${t === e.key ? t : `[[${t}]]`}`);
  const cites = e.cites.map((c) => {
    const p = provenance(c);
    return `- ${p.doc.title} ${p.doc.page != null ? `第 ${p.doc.page} 页` : p.doc.locator ?? ''}`.trimEnd();
  });
  const attrs = def.attrs.map(([k, t, u]) => `| ${k} | ${t} | ${u || '—'} |`);
  void data;
  void ver;
  return [
    '---', `id: object-${D.OBJECT_NAMES.indexOf(e.key) + 1}`, 'type: object', `aliases: [${def.aliases.join(', ')}]`, '---',
    `# ${e.key}`, '', def.summary, '', '## 属性', '| 属性 | 类型 | 单位 |', '|---|---|---|', ...attrs, '',
    ...(rels.length ? ['## 关系', ...rels, ''] : []), ...(cites.length ? ['## 出处', ...cites] : []),
  ].join('\n');
}

function entryFile(e: Entry): string {
  if (e.path === 'scripts/calc_loss_rate.py') return D.PY_LOSS;
  if (e.type === 'script') {
    return `"""${e.summary}只做计算，输入由调用方先查好。"""\n\nimport argparse\nimport json\n\n\ndef main() -> None:\n    parser = argparse.ArgumentParser(description=__doc__)\n    parser.add_argument("--value", type=float, required=True, help="输入值")\n    args = parser.parse_args()\n    print(json.dumps({"value": args.value}, ensure_ascii=False))\n\n\nif __name__ == "__main__":\n    main()`;
  }
  const uses = e.uses.map((u) => `- [[${u.split(':')[1]}]]`);
  const cites = e.cites.map((c) => {
    const p = provenance(c);
    return `- ${p.doc.title} ${p.doc.page != null ? `第 ${p.doc.page} 页` : p.doc.locator ?? ''}`.trimEnd();
  });
  return ['---', `id: ${e.type}-${e.title}`, `type: ${e.type}`, '---', `# ${e.title}`, '', e.summary, '',
    ...(uses.length ? ['## 用到', ...uses, ''] : []), ...(cites.length ? ['## 出处', ...cites] : [])].join('\n');
}

const MANIFEST = `name: 换热站运维本体
format: ontology-package/0.2
description: 一次网、换热站和补水系统的对象、操作与规则
entries:
  objects: 18
  operations: 11
  rules: 13
  metrics: 6
  scripts: 7`;

export class HubState {
  entries: Entry[] = buildEntries();
  versions: HubVersion[] = D.VERSIONS.map((v) => ({ ...v, kind: 'release', parent: v.parent }));
  current = '1.3.0';
  settings: PackageSettings = { default_version: '1.3.0', eval: { set_id: 'set_hs_01', cases: 36, auto_before_publish: true } };
  access: Access = {
    owner: D.ME.id,
    members: [
      { type: 'user', id: D.ME.id, name: D.ME.name, role: 'owner' },
      { type: 'group', id: 'grp_dispatch', name: '调度中心', role: 'asker', size: 6 },
      { type: 'group', id: 'grp_shift', name: '运行班组', role: 'asker', size: 24 },
      { type: 'group', id: 'grp_modeling', name: '建模组', role: 'builder', size: 3 },
    ],
    tenant_read: false,
  };
  deleted = new Set<string>();
  requests = 0;

  entry(id: string): Entry | undefined {
    return this.entries.find((e) => e.id === id || e.key === id);
  }

  versionInfo(v: HubVersion, data: DataState): VersionInfo {
    const sum = data.summary(v.version);
    const withProv = this.entries.filter((e) => e.cites.length).length;
    const total = this.entries.length;
    const evals = this.evaluations(v.version);
    return {
      version: v.version, kind: v.kind, parent: v.parent, created_at: v.created_at,
      origin: v.kind === 'release' ? { kind: 'modeling', workspace_id: 'mw_demo0001', run_id: 'run_demo0001' } : { kind: 'mapping' },
      created_by: { id: D.ME.id, name: D.ME.name }, digest: `sha256:${'0'.repeat(56)}${v.version.replace(/\./g, '')}`.slice(0, 71),
      is_current: v.version === this.current, counts: { ...D.COUNTS },
      health: {
        provenance: { with: withProv, total },
        mapping: { mapped: sum.attributes.mapped, total: sum.attributes.total, pending: sum.pending, skipped: sum.skipped },
        eval: evals.length ? { score: evals[0].score ?? 0, cases: evals[0].cases ?? 0, failed: evals[0].failed, at: evals[0].at, previous: 86 } : null,
      },
    };
  }

  evaluations(ver: string): Evaluation[] {
    const base = ver.split('.').slice(0, 2).join('.');
    if (base !== '1.3') return ver === '1.2.0' ? [{ id: 'ev_hs_120', state: 'done', score: 86, cases: 36, passed: 30, partial: 1, failed: 5, at: '2026-11-28T18:00:00+08:00' }] : [];
    return [{ id: 'ev_hs_130', state: 'done', score: 88, cases: 36, passed: 31, partial: 1, failed: 4, at: '2026-11-30T09:55:00+08:00' }];
  }

  failures(): Failure[] {
    return D.FAILURES.map((f) => ({ ...f }));
  }

  overview(ver: string, data: DataState): Overview {
    const info = this.versionInfo(this.versions.find((v) => v.version === ver) ?? this.versions[0], data);
    const sum = data.summary(ver);
    const noProv = this.entries.filter((e) => !e.cites.length).length;
    const todos: Overview['todos'] = [];
    if (noProv) todos.push({ kind: 'no_provenance', count: noProv, goto: 'lineage' });
    const unmapped = sum.objects.total - sum.objects.configured;
    if (unmapped) todos.push({ kind: 'unmapped_objects', count: unmapped, goto: 'datasource' });
    if (sum.pending) todos.push({ kind: 'pending_mappings', count: sum.pending, goto: 'datasource' });
    const ev = this.evaluations(ver)[0];
    const parent = this.versions.find((v) => v.version === ver)?.parent ?? null;
    const diff = this.diff(ver);
    return {
      counts: info.counts ?? {}, health: info.health ?? {}, todos,
      usage: { locked_sessions: 1, questions_7d: [5, 7, 4, 8, 6, 3, 9], questions_7d_total: 42, agents: [{ id: 'kb-consumer', name: '消费' }, { id: 'deepanalyze', name: 'DeepAnalyze' }] },
      eval: ev ? { score: ev.score ?? 0, cases: ev.cases ?? 0, at: ev.at, previous: 86, failed: ev.failed } : null,
      diff: parent ? { against: diff.against, changes: diff.changes.slice(0, 20), total: diff.total } : null,
      sources: [
        { kind: 'kb', kb_id: D.KB.id, name: D.KB.name, documents: 18 },
        { kind: 'upload', name: '上传资料', documents: 2 },
        { kind: 'connector', connector_id: D.RUN_DB, name: '运行数据库', tables: data.usedTables(ver).length },
      ],
    };
  }

  diff(ver: string): Diff {
    const v = this.versions.find((x) => x.version === ver);
    if (v?.kind === 'revision') return { against: v.parent ?? '', changes: [], total: 0 };
    const against = v?.parent ?? '1.2.0';
    return { against: ver === '1.3.0' ? '1.2.0' : against, changes: D.DIFF.map((c) => ({ ...c })), total: D.DIFF.length };
  }

  graph(center: string | null, mode: string): Graph {
    const objects = this.entries.filter((e) => e.type === 'object');
    const refs = this.entries.filter((e) => e.type !== 'object' && e.uses.length);
    const node = (e: Entry, hop?: 0 | 1 | 2): GraphNode => ({
      id: e.id, type: e.type, key: e.key, label: e.title, attributes_count: e.type === 'object' ? D.objectDef(e.key).attrs.length : 0, hop,
    });
    const relEdges: GraphEdge[] = D.RELATIONS.map(([s, l, t]) => ({ source: D.entryId('object', s), target: D.entryId('object', t), kind: 'relation', label: l, direction: 'out' }));
    const refEdges: GraphEdge[] = refs.flatMap((r) => r.uses.map((u) => ({ source: r.id, target: u, kind: 'reference' as const, label: '用到', direction: 'out' as const })));
    if (mode === 'all') return { nodes: [...objects, ...refs].map((e) => node(e)), edges: [...relEdges, ...refEdges] };
    const c = (center && this.entry(center)) || this.entry('object:补水泵');
    if (!c) return { nodes: [], edges: [] };
    const placed = new Map<string, 0 | 1 | 2>([[c.id, 0]]);
    const touch = (e: GraphEdge, id: string) => e.source === id || e.target === id;
    const other = (e: GraphEdge, id: string) => (e.source === id ? e.target : e.source);
    const nbEdges = c.type === 'object' ? relEdges.filter((e) => touch(e, c.id)) : refEdges.filter((e) => touch(e, c.id));
    for (const e of nbEdges) if (!placed.has(other(e, c.id))) placed.set(other(e, c.id), 1);
    if (c.type === 'object') for (const e of refEdges) if (touch(e, c.id) && !placed.has(e.source)) placed.set(e.source, 1);
    const nbs = [...placed].filter(([id, h]) => h === 1 && id.startsWith('object:')).map(([id]) => id);
    for (const n of nbs) {
      const e = relEdges.find((x) => touch(x, n) && !touch(x, c.id));
      if (e && !placed.has(other(e, n))) placed.set(other(e, n), 2);
    }
    const nodes = [...placed].map(([id, hop]) => node(this.entry(id) as Entry, hop));
    const ids = new Set(placed.keys());
    const edges = [...relEdges, ...refEdges].filter((e) => ids.has(e.source) && ids.has(e.target));
    return { nodes, edges };
  }

  entryDetail(id: string, ver: string, data: DataState): EntryDetail | null {
    const e = this.entry(id);
    if (!e) return null;
    const detail: EntryDetail = {
      id: e.id, type: e.type, key: e.key, title: e.title, path: e.path, aliases: e.aliases, summary: e.summary,
      referenced_by: this.entries.filter((x) => x.uses.includes(e.id)).map((x) => ({ id: x.id, type: x.type, title: x.title })),
      uses: e.uses.map((u) => ({ id: u, type: 'object', title: u.split(':')[1] })),
      sources: e.cites.map(provenance),
    };
    if (e.type === 'object') {
      const m = data.objectView(ver, e.key);
      detail.attributes = D.objectDef(e.key).attrs.map(([key, type, unit]) => {
        const a = m?.attributes.find((x) => x.key === key);
        const mapped = a && a.table && a.column && a.status !== 'skipped';
        return {
          key, name: key, type, unit: unit || undefined,
          mapping: mapped ? { connector_id: m?.connector_id ?? undefined, connector_name: '运行数据库', table: a.table, column: a.column, status: a.status } : null,
        };
      });
      detail.relations = D.RELATIONS.filter(([s, , t]) => s === e.key || t === e.key)
        .map(([s, l, t]) => ({ label: l, target: D.entryId('object', s === e.key ? t : s), direction: s === e.key ? 'out' : 'in' }));
    }
    return detail;
  }

  files(): FileNode[] {
    const size = (s: string) => new TextEncoder().encode(s).length;
    const out: FileNode[] = [{ path: 'manifest.yaml', kind: 'file', size: size(MANIFEST) }, { path: 'index.md', kind: 'file', size: size(this.index()) }];
    const dirs: [string, Entry[]][] = [
      ['objects', D.OBJECT_FILE_ORDER.map((n) => this.entry(D.entryId('object', n)) as Entry)],
      ['operations', this.entries.filter((e) => e.type === 'operation')],
      ['rules', this.entries.filter((e) => e.type === 'rule')],
      ['metrics', this.entries.filter((e) => e.type === 'metric')],
      ['scripts', this.entries.filter((e) => e.type === 'script')],
    ];
    for (const [dir, list] of dirs) {
      out.push({ path: dir, kind: 'dir', count: list.length });
      for (const e of list) out.push({ path: e.path, kind: 'file', size: size(this.fileText(e.path) ?? '') });
    }
    out.push({ path: 'mappings', kind: 'dir', count: 1 }, { path: 'mappings/object-data-mappings.json', kind: 'file', size: 2048 });
    return out;
  }

  index(): string {
    return ['# 换热站运维本体', '', '一次网、换热站和补水系统的对象、操作与规则。', '', '## 对象', ...['补水泵', ...D.OBJECT_NAMES.filter((n) => n !== '补水泵')].map((n) => `- [[${n}]]`)].join('\n');
  }

  fileText(path: string, data?: DataState, ver = '1.3.0'): string | null {
    if (path === 'manifest.yaml') return MANIFEST;
    if (path === 'index.md') return this.index();
    if (path === 'mappings/object-data-mappings.json') return data ? JSON.stringify(data.packageMappings(ver), null, 2) : '{}';
    const e = this.entries.find((x) => x.path === path);
    if (!e) return null;
    return e.type === 'object' ? objectFile(e, data as DataState, ver) : entryFile(e);
  }

  search(q: string): SearchHit[] {
    const s = q.trim().toLowerCase();
    if (!s) return [];
    const hits: SearchHit[] = [];
    for (const e of this.entries) {
      const hay = [e.title, ...e.aliases].join(' ').toLowerCase();
      const inBody = e.summary.toLowerCase().includes(s);
      if (hay.includes(s) || inBody) hits.push({ kind: 'entry', id: e.id, type: e.type, title: e.title, path: e.path, snippet: e.summary });
    }
    return hits.slice(0, 50);
  }

  lineage(source: string | null, data: DataState, ver: string): Lineage {
    const groupItems = (g: 'kb' | 'upload' | 'table') => D.DOCS.filter((d) => d.group === g).map((d) => ({ id: d.id, title: d.title, kind: d.title.split('.').pop() }));
    const sources: Lineage['sources'] = [
      { id: D.KB.id, kind: 'kb', name: D.KB.name, kb_id: D.KB.id, documents: 18, items: groupItems('kb') },
      { id: 'upload', kind: 'upload', name: '上传资料', documents: 2, items: groupItems('upload') },
      { id: D.RUN_DB, kind: 'connector', name: '运行数据库', tables: 3, items: groupItems('table') },
    ];
    const typeOrder: EntryType[] = ['object', 'operation', 'rule', 'metric'];
    const firsts: Record<string, string[]> = { rule: ['定压点低压报警', '失水率超限上报', '补水泵启停'] };
    const entries = typeOrder.map((type) => {
      const all = this.entries.filter((e) => e.type === type);
      const withProv = all.filter((e) => e.cites.length);
      const lead = firsts[type] ?? [];
      const ordered = [...lead.map((t) => withProv.find((e) => e.title === t) as Entry), ...withProv.filter((e) => !lead.includes(e.title))];
      return { type, count: all.length, entries: ordered.slice(0, 5).map((e) => ({ id: e.id, title: e.title, sources_count: e.cites.length, type })) };
    });
    const noProv = D.NO_PROVENANCE.map((id) => this.entry(id) as Entry);
    const links: Lineage['links'] = [];
    for (const e of this.entries) for (const c of e.cites) links.push({ source_doc: c.doc, entry_id: e.id });
    for (const o of data.objectsFor(ver)) {
      for (const t of o.tables) if (t.role === 'primary' && D.DOCS.some((d) => d.id === `tb_${t.name}`)) links.push({ source_doc: `tb_${t.name}`, entry_id: D.entryId('object', o.key) });
    }
    const filtered = source ? sources.filter((s) => s.id === source) : sources;
    return {
      sources: filtered,
      entries,
      no_provenance: { count: noProv.length, entries: noProv.map((e) => ({ id: e.id, title: e.title, sources_count: 0, type: e.type })) },
      links: source ? links.filter((l) => filtered.some((g) => g.items.some((it) => it.id === l.source_doc))) : links,
    };
  }

  lineageEntry(id: string): LineageDetail | null {
    const e = this.entry(id);
    if (!e) return null;
    return {
      entry: { id: e.id, type: e.type, title: e.title, path: e.path },
      summary: e.summary,
      sources: e.cites.map(provenance),
      history: D.HISTORY[e.id] ?? [{ version: '1.0.0', note: '引入' }],
    };
  }
}
