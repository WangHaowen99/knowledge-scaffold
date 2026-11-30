// 图谱 (ontology-package/v1 §5): radial two-hop view or the whole graph, type
// filter, the centre's attribute card, a 0.6 s move when the centre changes, and
// the entry's details on the right.

import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import type { EntryDetail, EntryType, Graph, Provenance } from '../api/types.ts';
import { navigate } from '../host.ts';
import { entryKey, fileKind, pageLabel, totalEntries, TYPE_CLS, TYPE_LABEL } from '../logic/format.ts';
import { interpolate, layoutAll, layoutTwoHop, neighbourSegment, type Placed, type Point } from '../logic/graphLayout.ts';
import { Fi, Tap, TBtn, fadeStyle } from '../ui/common.tsx';
import { Icon } from '../ui/Icon.tsx';
import { useApi, useLoad } from '../ui/load.ts';
import type { PkgCtx } from './PackagePage.tsx';

const FILTERS: [string, EntryType | null][] = [['全部', null], ['对象', 'object'], ['操作', 'operation'], ['规则', 'rule'], ['指标', 'metric'], ['脚本', 'script']];
const COUNT_KEY: Record<EntryType, 'objects' | 'operations' | 'rules' | 'metrics' | 'scripts'> = {
  object: 'objects', operation: 'operations', rule: 'rules', metric: 'metrics', script: 'scripts',
};
const MOVE_S = 0.6;

export function normalizeEntryId(sel: string | null): string | null {
  if (!sel) return null;
  return sel.includes(':') ? sel : `object:${sel}`;
}

function useAnimationFrames(active: boolean, ms: number, trigger: unknown): void {
  const [, setFrame] = useState(0);
  useEffect(() => {
    if (!active) return undefined;
    let raf = 0;
    const end = performance.now() + ms;
    const step = () => {
      setFrame((f) => f + 1);
      if (performance.now() < end) raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [active, ms, trigger]);
}

export function GraphTab({ ctx }: { ctx: PkgCtx }) {
  const api = useApi();
  const [mode, setMode] = useState<'two' | 'all'>('two');
  const [filter, setFilter] = useState<EntryType | null>(null);
  const [zoom, setZoom] = useState(1);
  const selId = normalizeEntryId(ctx.route.sel);
  const graphKey = mode === 'all' ? `p:${ctx.pid}:${ctx.ver}:graph:all` : `p:${ctx.pid}:${ctx.ver}:graph:two:${selId ?? ''}`;
  const g = useLoad(graphKey, () => api.graph(ctx.pid, ctx.ver, mode === 'all' ? null : selId, mode === 'all' ? 'all' : 'two_hop'), { keep: true });
  const data = g.data;
  const centre = selId ?? data?.nodes.find((n) => n.hop === 0)?.id ?? data?.nodes.find((n) => n.type === 'object')?.id ?? null;
  const detail = useLoad(centre ? `p:${ctx.pid}:${ctx.ver}:entry:${centre}` : null, () => api.entry(ctx.pid, ctx.ver, centre as string), { keep: true });

  const layout = useMemo(() => {
    if (!data || !centre) return null;
    if (mode === 'all') return layoutAll(data);
    // a two-hop answer for another centre is still on screen while the new one loads
    return data.nodes.some((n) => n.id === centre && n.hop === 0) || !selId ? layoutTwoHop(data, centre) : null;
  }, [data, centre, mode, selId]);

  // the move: remember where every node was drawn when a new layout arrives
  const drawn = useRef<Map<string, Point>>(new Map());
  const anim = useRef<{ layout: unknown; prev: Map<string, Point> | null; t0: number }>({ layout: null, prev: null, t0: 0 });
  const lastLayout = useRef<typeof layout>(null);
  const shownLayout = layout ?? lastLayout.current;
  if (layout && anim.current.layout !== layout) {
    anim.current = { layout, prev: anim.current.layout ? new Map(drawn.current) : null, t0: performance.now() };
    lastLayout.current = layout;
  }
  useAnimationFrames(Boolean(anim.current.prev), (MOVE_S + 0.6) * 1000, anim.current.layout);
  const progress = (performance.now() - anim.current.t0) / 1000 / MOVE_S;
  const pos = shownLayout ? interpolate(shownLayout.nodes, anim.current.prev, progress) : new Map<string, Placed>();
  drawn.current = new Map([...pos].map(([id, p]) => [id, { x: p.x, y: p.y }]));
  const prev = anim.current.prev;
  const fresh = (id: string) => (prev && !prev.has(id) ? fadeStyle(0.2, 0.35) : undefined);

  // the whole graph keeps the centre the two-hop view had (possibly picked by onto-hub)
  const switchMode = (next: 'two' | 'all') => {
    if (next === 'all' && !selId && centre) ctx.move({ sel: centre }, { replace: true });
    setMode(next);
  };
  const select = (id: string) => {
    if (id !== centre) ctx.move({ sel: id }, { replace: true });
  };
  const counts = ctx.versions.find((v) => v.version === ctx.ver)?.counts ?? ctx.pkg.counts ?? {};
  const dimT = (t: EntryType) => (filter !== null && filter !== t ? ' dimt' : '');

  return (
    <>
      <div className="trace">
        <div className="seg" style={{ margin: 0 }}>
          {FILTERS.map(([label, t]) => (
            <Tap key={label} className={filter === t ? 'on' : ''} k={`tf:${label}`} onClick={() => setFilter(t)}>
              {t && TYPE_CLS[t] && <i className={`dt c-${TYPE_CLS[t]}`} />}{label} <em>{t ? counts[COUNT_KEY[t]] ?? 0 : totalEntries(counts)}</em>
            </Tap>
          ))}
        </div>
        <span className="sp" />
        <div className="seg2">
          <Tap className={mode === 'two' ? 'on' : ''} k="gm:two" onClick={() => switchMode('two')}>两跳</Tap>
          <Tap className={mode === 'all' ? 'on' : ''} k="gm:all" onClick={() => switchMode('all')}>全图</Tap>
        </div>
      </div>
      <div className="split pane" style={{ marginTop: 14, gap: 24 }}>
        <div className="wgraph" data-k="gcanvas">
          <div className="stage2" style={{ transform: `scale(${zoom})` }}>
            {shownLayout && data && centre && (mode === 'all'
              ? <AllView data={data} pos={pos} centre={centre} dimT={dimT} fresh={fresh} select={select} />
              : <TwoHopView pos={pos} centre={centre} detail={detail.data?.id === centre ? detail.data : undefined} dimT={dimT} fresh={fresh} select={select} />)}
          </div>
          {g.error && <div className="empty2">{g.error.message}</div>}
          {data && data.nodes.length === 0 && <div className="empty2">这个版本还没有条目</div>}
          <div className="legend">
            <span><i className="dt c-obj" />对象</span><span><i className="dt c-op" />操作</span><span><i className="dt c-rule" />规则</span><span><i className="dt c-met" />指标</span>
            <span><svg width="18" height="6"><path d="M0 3h18" stroke="#9db6ee" strokeWidth="1.6" /></svg>关系</span>
            <span><svg width="18" height="6"><path d="M0 3h18" stroke="#c4c4cc" strokeDasharray="3 3" /></svg>引用</span>
          </div>
          <div className="zoom">
            <Tap title="放大" onClick={() => setZoom((z) => Math.min(2, z * 1.2))}><Icon name="plus" /></Tap>
            <Tap title="缩小" onClick={() => setZoom((z) => Math.max(0.4, z / 1.2))}><Icon name="minus" /></Tap>
            <Tap title="复原" onClick={() => setZoom(1)}><Icon name="fit" /></Tap>
          </div>
        </div>
        <div className="wside" data-k="gside">
          {detail.data && <EntrySide e={detail.data} ctx={ctx} select={select} />}
        </div>
      </div>
    </>
  );
}

type ViewProps = {
  pos: Map<string, Placed>;
  centre: string;
  dimT: (t: EntryType) => string;
  fresh: (id: string) => ReturnType<typeof fadeStyle> | undefined;
  select: (id: string) => void;
};

function Svg({ children }: { children: ReactNode }) {
  return (
    <svg className="edges" viewBox="0 0 616 668" style={{ width: 616, height: 668 }}>
      <defs><marker id="ah" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0 8 4 0 8z" fill="#9db6ee" /></marker></defs>
      {children}
    </svg>
  );
}

function AllView({ data, pos, centre, dimT, fresh, select }: ViewProps & { data: Graph }) {
  const edges: ReactNode[] = [];
  data.edges.forEach((e, i) => {
    const a = pos.get(e.source);
    const b = pos.get(e.target);
    if (!a || !b) return;
    if (e.kind === 'relation') {
      const hot = e.source === centre || e.target === centre;
      edges.push(<path key={i} d={`M${a.x} ${a.y} L${b.x} ${b.y}`} stroke={hot ? '#9db6ee' : '#e6e6ea'} strokeWidth={hot ? 1.6 : 1} />);
    } else edges.push(<path key={i} d={`M${a.x} ${a.y} L${b.x} ${b.y}`} stroke="#ececf0" strokeDasharray="3 4" />);
  });
  return (
    <>
      <Svg>{edges}</Svg>
      {[...pos.values()].map((v) => (
        <div
          key={v.id}
          className={`gn ${v.id === centre ? 'big' : v.k === 'allref' ? 'sm' : ''}${dimT(v.type)}`}
          style={{ left: v.x, top: v.y, ...fresh(v.id) }}
          data-k={`gn:${v.label}`}
          role="button"
          tabIndex={0}
          onClick={() => select(v.id)}
        >
          <i className={`d c-${TYPE_CLS[v.type] || 'ent'}`} />{v.label}
        </div>
      ))}
    </>
  );
}

function TwoHopView({ pos, centre, detail, dimT, fresh, select }: ViewProps & { detail?: EntryDetail }) {
  const c = pos.get(centre);
  if (!c) return null;
  const edges: ReactNode[] = [];
  const labels: ReactNode[] = [];
  for (const v of pos.values()) {
    if (v.k === 'nb') {
      const [sx, sy, ex, ey] = neighbourSegment(c, v, v.out ?? true);
      const [x1, y1, x2, y2] = neighbourSegment(c, v, true);
      edges.push(<path key={`e${v.id}`} d={`M${sx.toFixed(1)} ${sy.toFixed(1)} L${ex.toFixed(1)} ${ey.toFixed(1)}`} stroke="#9db6ee" strokeWidth="1.8" markerEnd="url(#ah)" />);
      if (v.edgeLabel) labels.push(<span key={`l${v.id}`} className="rl hot" style={{ left: Math.round((x1 + x2) / 2), top: Math.round((y1 + y2) / 2) }}>{v.edgeLabel}</span>);
    }
    if (v.k === 'ref') edges.push(<path key={`e${v.id}`} d={`M${c.x + 96} ${c.y} C${c.x + 150} ${c.y} ${v.x - 110} ${v.y} ${v.x - 64} ${v.y}`} stroke="#d4d4d8" strokeDasharray="4 4" fill="none" />);
    if (v.k === 'dim' && v.parent) {
      const p = pos.get(v.parent);
      if (p) edges.push(<path key={`e${v.id}`} d={`M${p.x} ${p.y} L${v.x} ${v.y}`} stroke="#ececf0" />);
    }
  }
  const nodes: ReactNode[] = [];
  for (const v of pos.values()) {
    const st = fresh(v.id);
    const onClick = () => select(v.id);
    if (v.k === 'center') nodes.push(<CentreCard key={v.id} v={v} detail={detail} dim={dimT(v.type)} style={st} />);
    else if (v.k === 'nb') {
      nodes.push(
        <div key={v.id} className={`ern${dimT(v.type)}`} style={{ left: v.x - 66, top: v.y - 21, ...st }} data-k={`gn:${v.label}`} role="button" tabIndex={0} onClick={onClick}>
          <i className={`d c-${TYPE_CLS[v.type] || 'obj'}`} />{v.label}{v.type === 'object' && <em>{v.attrs} 属性</em>}
        </div>,
      );
    } else if (v.k === 'ref') {
      nodes.push(
        <div key={v.id} className={`gp${dimT(v.type)}`} style={{ left: v.x, top: v.y, ...st }} data-k={`gn:${v.label}`} role="button" tabIndex={0} onClick={onClick}>
          <i className={`d c-${TYPE_CLS[v.type] || 'ent'}`} />{v.label}
        </div>,
      );
    } else {
      nodes.push(
        <div key={v.id} className={`gn sm${dimT(v.type)}`} style={{ left: v.x, top: v.y, ...st }} data-k={`gn:${v.label}`} role="button" tabIndex={0} onClick={onClick}>
          <i className="d c-ent" />{v.label}
        </div>,
      );
    }
  }
  return (
    <>
      <Svg>{edges}</Svg>
      {labels}
      {nodes}
    </>
  );
}

function CentreCard({ v, detail, dim, style }: { v: Placed; detail?: EntryDetail; dim: string; style?: ReturnType<typeof fadeStyle> }) {
  const isObject = v.type === 'object';
  const rows = isObject
    ? (detail?.attributes ?? []).slice(0, 4).map((a) => ({ key: a.key, unit: a.unit || a.type || '', mapped: Boolean(a.mapping && a.mapping.status !== 'pending') }))
    : (detail?.uses ?? []).slice(0, 4).map((u) => ({ key: u.title, unit: '对象', mapped: true }));
  return (
    <div className={`er sel big${dim}`} style={{ left: v.x - 95, top: v.y - 72, ...style }}>
      <div className="eh"><i className={`d c-${TYPE_CLS[v.type] || 'obj'}`} />{v.label}<em>{isObject ? `${v.attrs} 属性` : TYPE_LABEL[v.type]}</em></div>
      {rows.map((a) => (
        <div className="ea" key={a.key}>
          {isObject ? <span className={`mp${a.mapped ? '' : ' no'}`}><Icon name="db" /></span> : <i className="d c-obj" style={{ width: 7, height: 7, borderRadius: '50%' }} />}
          {a.key}<span className="u">{a.unit}</span>
        </div>
      ))}
    </div>
  );
}

function sourceLine(p: Provenance): string {
  const where = p.doc.kind === 'kb' ? p.doc.kb_name ?? '知识库' : p.doc.kind === 'upload' ? '上传资料' : '数据表';
  const at = pageLabel(p.doc);
  return at ? `${where} · ${at}` : where;
}

function openSource(p: Provenance) {
  navigate({ kind: 'kb', kb_id: p.doc.kb_id, doc_id: p.doc.doc_id, page: p.doc.page, anchor: p.anchor, title: p.doc.title });
}

export function SourceList({ sources }: { sources: Provenance[] }) {
  return (
    <div style={{ border: '1px solid var(--b)', borderRadius: 12 }}>
      {sources.map((s, i) => (
        <div className="src" key={`${s.anchor}${i}`} role="button" tabIndex={0} onClick={() => openSource(s)}>
          <Fi t={fileKind(s.doc.title, 'pdf')} />
          <div style={{ minWidth: 0 }}><div className="t">{s.doc.title}</div><div className="p">{sourceLine(s)}</div></div>
          <span className="go"><Icon name="right" /></span>
        </div>
      ))}
    </div>
  );
}

function EntrySide({ e, ctx, select }: { e: EntryDetail; ctx: PkgCtx; select: (id: string) => void }) {
  const toFile = () => ctx.move({ tab: 'f', sel: e.path });
  const toLineage = () => ctx.move({ tab: 'l', sel: e.id });
  const head = (
    <div className="wt">
      <b>{e.title}</b><span className={`tp ${TYPE_CLS[e.type]}`}>{TYPE_LABEL[e.type]}</span><span className="sp" />
      <TBtn icon="file" k="goto:f" onClick={toFile}>文件</TBtn><TBtn icon="lineage" k="goto:l" onClick={toLineage}>血缘</TBtn>
    </div>
  );
  const sources = e.sources ?? [];
  if (e.type !== 'object') {
    const uses = e.uses ?? [];
    return (
      <>
        {head}
        <div className="wmeta"><code>{e.path}</code></div>
        <div className="sm2"><b>{e.summary}</b></div>
        <div className="lbl">用到（{uses.length}）</div>
        <div className="wl">{uses.map((u) => <span key={u.id} className="wk" role="button" tabIndex={0} onClick={() => select(u.id)}><i className="d c-obj" />{u.title}</span>)}</div>
        <div className="lbl">来源（{sources.length}）</div>
        <SourceList sources={sources} />
      </>
    );
  }
  const attrs = e.attributes ?? [];
  const rels = e.relations ?? [];
  const refs = e.referenced_by ?? [];
  const connector = attrs.find((a) => a.mapping?.connector_name)?.mapping?.connector_name;
  return (
    <>
      {head}
      <div className="wmeta"><code>{e.path}</code>别名：{e.aliases?.length ? e.aliases.join('、') : '—'}</div>
      <div className="sm2">{e.summary}</div>
      <div className="lbl">属性（{attrs.length}）<span className="sp" />{connector && <><Icon name="db" style={{ width: 12, height: 12 }} />{connector}</>}</div>
      <table className="at">
        <tbody>
          {attrs.map((a) => {
            const m = a.mapping;
            const text = !m ? '未接数据' : m.status === 'pending' ? '待确认' : `${m.table}.${m.column}`;
            return (
              <tr key={a.key}>
                <td className="k">{a.name ?? a.key}</td><td className="t">{a.unit || a.type}</td>
                <td className={`m${!m || m.status === 'pending' ? ' no' : ''}`}>{text}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <div className="lbl">关系（{rels.length}）</div>
      <div className="wl">
        {rels.slice(0, 4).map((r, i) => (
          <span key={`${r.label}${r.target}${i}`} className="rk" role="button" tabIndex={0} onClick={() => select(r.target)}>
            <b>{r.label} {r.direction === 'out' ? '→' : '←'}</b>{entryKey(r.target)}
          </span>
        ))}
      </div>
      <div className="lbl">被引用（{refs.length}）</div>
      <div className="wl">{refs.map((r) => <span key={r.id} className="wk" role="button" tabIndex={0} onClick={() => select(r.id)}><i className={`d c-${TYPE_CLS[r.type] || 'ent'}`} />{r.title}</span>)}</div>
      <div className="lbl">来源（{sources.length}）</div>
      <SourceList sources={sources} />
    </>
  );
}
