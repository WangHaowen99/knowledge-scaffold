// 数据源 (ontology-data/v1 §3–§5): which table each object reads, how the tables
// join, which column each attribute takes; AI auto-configuration with live steps;
// trial queries; edits that change a mapping go to a draft published as a revision.

import { useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import type {
  ConnectorSchema, JobStepId, Mapping, MappingObject, MappingOp, MappingTable, MappingTest, Sample, TestResult,
} from '../api/types.ts';
import { openConnector } from '../host.ts';
import { cnCount, hhmm, mmdd, nextRevision } from '../logic/format.ts';
import {
  allConfigured, detailLine, dsGroups, fanoutRows, graphItemsLabel, isConfigured, issues, joinLabel, joinText,
  mapTables, objectBadge, relationText, statusSource, tableLabel, tableTags, type DsGroup,
} from '../logic/mappingView.ts';
import { Spin, Tap, fadeStyle, inStyle, toast } from '../ui/common.tsx';
import { Icon } from '../ui/Icon.tsx';
import { invalidate, useApi, useLoad } from '../ui/load.ts';
import type { PkgCtx } from './PackagePage.tsx';

type StepState = { state: 'running' | 'done' | 'failed'; result?: string; at: number };
// connectorId: the connector being bound (graph steps), null for the package's own auto-configuration
type JobView = { id: string; connectorId: string | null; steps: Partial<Record<JobStepId, StepState>>; finished: boolean; scope: string };

const REL_STEPS: [JobStepId, string][] = [['read_schema', '读表结构和样例数据'], ['map_objects', '对象对到表'], ['map_attributes', '属性对到字段'], ['find_joins', '找关联键'], ['test', '试查']];
const GRAPH_STEPS: [JobStepId, string][] = [['read_schema', '读图结构'], ['map_objects', '节点对到对象'], ['find_joins', '关系对到关系'], ['test', '试查']];

type Trial = { kind: 'one'; object: string; res: MappingTest } | { kind: 'all'; res: MappingTest };
type Editor = { kind: 'field'; object: string; attribute: string; missing: boolean } | { kind: 'join'; object: string; table: string };

export function DataSourceTab({ ctx }: { ctx: PkgCtx }) {
  const api = useApi();
  const mapKey = `p:${ctx.pid}:${ctx.ver}:mapping`;
  const mapping = useLoad(mapKey, () => api.mapping(ctx.pid, ctx.ver), { keep: true });
  const connectors = useLoad(`p:${ctx.pid}:connectors`, () => api.connectors());
  const m = mapping.data;
  const conns = connectors.data ?? [];
  const mainConn = m?.objects.find((o) => o.connector_id)?.connector_id ?? conns.find((c) => c.type !== 'neo4j')?.id ?? null;
  const schema = useLoad(mainConn ? `schema:${mainConn}` : null, () => api.schema(mainConn as string));

  const sel = ctx.route.sel;
  const [job, setJob] = useState<JobView | null>(null);
  const [fresh, setFresh] = useState<Set<string>>(new Set());
  const before = useRef<Set<string> | null>(null);
  const [trial, setTrial] = useState<Trial | null>(null);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const groups = useMemo(() => (m ? dsGroups(m, conns) : []), [m, conns]);
  const graphGroup = groups.find((g): g is Extract<DsGroup, { kind: 'graph' }> => g.kind === 'graph' && g.connectorId === sel);
  const selObject = m?.objects.find((o) => o.key === sel) ?? null;

  // follow an auto-mapping job (started here, or handed over in the URL by the connector page)
  const jobId = ctx.route.job;
  useEffect(() => {
    if (!jobId) return undefined;
    // a job handed over by the connector page comes with the new connector selected
    const connectorId = sel?.startsWith('con_') ? sel : null;
    setJob((j) => (j?.id === jobId ? j : { id: jobId, connectorId, steps: {}, finished: false, scope: j?.scope ?? '' }));
    return api.jobEvents(jobId, {
      event: (_seq, event, data) => {
        const d = data as { id?: JobStepId; state?: StepState['state']; result?: string };
        if (event === 'step' && d.id) {
          setJob((j) => (j ? { ...j, steps: { ...j.steps, [d.id as JobStepId]: { state: d.state ?? 'running', result: d.result, at: Date.now() } } } : j));
          if (d.state === 'done') invalidate(mapKey);
        }
        if (event === 'finished') {
          setJob((j) => (j ? { ...j, finished: true } : j));
          invalidate(mapKey);
          invalidate(`p:${ctx.pid}:connectors`);
        }
      },
      error: (_code, message) => toast(message, true),
    });
  }, [api, jobId, mapKey, ctx.pid]);

  // objects the running job configured are "刚配的"
  useEffect(() => {
    if (!m || !before.current) return;
    const now = m.objects.filter(isConfigured).map((o) => o.key);
    const added = now.filter((k) => !before.current?.has(k));
    if (added.length && added.some((k) => !fresh.has(k))) setFresh(new Set([...fresh, ...added]));
  }, [m, fresh]);

  const setSel = (s: string | null) => {
    setTrial(null);
    setEditor(null);
    ctx.move({ sel: s }, { replace: true });
  };

  const runAuto = async () => {
    if (!m || busy) return;
    setBusy('auto');
    try {
      before.current = new Set(m.objects.filter(isConfigured).map((o) => o.key));
      const left = m.objects.filter((o) => !isConfigured(o)).length;
      const r = await api.autoMap(ctx.pid, ctx.ver, {});
      const connName = conns.find((c) => c.id === mainConn)?.name ?? '数据库';
      setJob({ id: r.job_id, connectorId: null, steps: {}, finished: false, scope: `${connName} · ${left ? `其余 ${left} 个对象` : '全部对象'}` });
      setTrial(null);
      setEditor(null);
      ctx.move({ sel: null, job: r.job_id }, { replace: true });
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy(null);
    }
  };

  const patch = async (ops: MappingOp[]) => {
    if (!m) return;
    try {
      await api.patchMapping(ctx.pid, ctx.ver, m.rev, ops);
    } catch (e) {
      toast((e as Error).message, true);
    }
    setTrial(null);
    invalidate(mapKey);
  };

  const runTest = async (object?: string) => {
    if (busy) return;
    setBusy(object ? 'test' : 'testall');
    setEditor(null);
    try {
      const res = await api.testMapping(ctx.pid, ctx.ver, { object, use_draft: true });
      if (object) setTrial({ kind: 'one', object, res });
      else {
        setTrial({ kind: 'all', res });
        if (sel) ctx.move({ sel: null }, { replace: true });
      }
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy(null);
    }
  };

  const publish = async () => {
    try {
      const r = await api.publishDraft(ctx.pid);
      const vers = await api.versions(ctx.pid);
      const current = vers.find((v) => v.version === r.version)?.is_current;
      toast(`已发布 v${r.version}${current ? '，新会话默认使用' : ''}`);
      invalidate('pkgs');
      invalidate(`p:${ctx.pid}:versions`);
      ctx.move({ ver: r.version }, { replace: true });
    } catch (e) {
      toast((e as Error).message, true);
    }
  };
  const discard = async () => {
    try {
      await api.discardDraft(ctx.pid);
      invalidate(mapKey);
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  const bind = (g?: Extract<DsGroup, { kind: 'suggestion' }>) => {
    const s = g?.suggestion ?? m?.suggestions?.[0];
    openConnector({ type: s?.type ?? null, pkg: ctx.pid, ver: ctx.ver, name: s?.name ?? null });
  };

  if (mapping.error && !m) return <div className="errline"><Icon name="x" />{mapping.error.message}</div>;
  if (!m) return null;

  const draft = m.draft && m.draft.edits > 0 ? m.draft : null;
  const tags = tableTags(m);
  const crumbName = selObject?.key ?? graphGroup?.name ?? null;
  let mid;
  if (graphGroup) mid = <GraphMap g={graphGroup} />;
  else if (selObject) {
    mid = <ObjectView m={m} o={selObject} tags={tags} schema={schema.data ?? null} editor={editor} setEditor={setEditor} patch={patch} test={() => runTest(selObject.key)} testing={busy === 'test'} />;
  } else mid = <MapView m={m} schema={schema.data ?? null} fresh={fresh} setSel={setSel} running={Boolean(job && !job.finished && !job.connectorId)} />;

  return (
    <>
      <div className="trace">
        <Tap className="crumb2" k="dso:" onClick={() => setSel(null)}><Icon name="db" style={{ width: 14, height: 14 }} />全部对象</Tap>
        {crumbName && <><span className="to"><Icon name="right" /></span><b style={{ color: '#18181b', fontWeight: 600 }}>{crumbName}</b></>}
        <span className="sp" />
        <Tap className="btn sm" k="ds-bindall" onClick={() => bind()}><Icon name="plus" style={{ width: 14, height: 14 }} />绑定连接器</Tap>
        <Tap className="btn sm" k="ds-testall" onClick={() => runTest()}>{busy === 'testall' ? <Spin /> : <Icon name="play" style={{ width: 13, height: 13 }} />}整体试查</Tap>
        <Tap className="btn sm pri" k="dsai" onClick={runAuto}>{busy === 'auto' ? <Spin /> : <Icon name="sparkle" style={{ width: 14, height: 14 }} />}AI 自动配置</Tap>
      </div>
      {draft && (
        <div className="vbar" style={inStyle()}>
          <Icon name="history" style={{ width: 14, height: 14 }} />改动存为 v{nextRevision(ctx.ver)} · 已改 {draft.edits} 处
          <span className="sp" />
          <Tap className="btn sm" k="ds-discard" onClick={discard}>放弃</Tap>
          <Tap className="btn sm pri" k="ds-pub" onClick={publish}>发布 v{nextRevision(ctx.ver)}</Tap>
        </div>
      )}
      <div className={`split pane${draft ? ' with-bar' : ''}`} style={{ marginTop: 12, gap: 16 }}>
        <DsList groups={groups} sel={sel} fresh={fresh} setSel={setSel} bind={bind} />
        <div className="dmid">{mid}</div>
        <div className="wside dss" data-k="dsside">
          <Side m={m} ctx={ctx} sel={sel} selObject={selObject} graphGroup={graphGroup} job={job} trial={trial} editor={editor} tags={tags} schema={schema.data ?? null} mainConn={mainConn} />
        </div>
      </div>
    </>
  );
}

// ---------- left: connectors and their objects ----------
function DsList({ groups, sel, fresh, setSel, bind }: {
  groups: DsGroup[]; sel: string | null; fresh: Set<string>; setSel: (s: string | null) => void; bind: (g?: Extract<DsGroup, { kind: 'suggestion' }>) => void;
}) {
  const pill = (status?: string) => (status === 'error' ? <span className="pill bad">连接失败</span> : status === 'untested' ? <span className="pill gray">未测试</span> : <span className="pill">已连接</span>);
  return (
    <div className="dsl" data-k="dslist">
      {groups.map((g, gi) => {
        const head = (icon: 'db' | 'graph', right: React.ReactNode) => (
          <div className="dsg" style={gi ? { marginTop: 14 } : undefined} data-k={g.kind === 'relational' ? undefined : 'ds-graph'}>
            <span className="ic"><Icon name={icon} /></span><div><b>{g.name}</b><i>{g.typeLabel}</i></div>{right}
          </div>
        );
        if (g.kind === 'relational') {
          return (
            <div key={`r${g.connectorId ?? gi}`}>
              {head('db', g.connectorId ? pill(g.status) : null)}
              {g.objects.map((o) => {
                const on = isConfigured(o);
                const b = objectBadge(o);
                return (
                  <div key={o.key} className={`dso${sel === o.key ? ' on' : ''}${on ? '' : ' off'}`} data-k={`dso:${o.key}`} role="button" tabIndex={0} onClick={() => setSel(o.key)}>
                    <i className="dt c-obj" /><span className="nm">{o.key}</span>
                    <span key={`${b.cls}${b.text}`} style={fresh.has(o.key) ? fadeStyle() : undefined} className={b.cls}>{b.text}</span>
                  </div>
                );
              })}
            </div>
          );
        }
        if (g.kind === 'graph') {
          return (
            <div key={`g${g.connectorId}`}>
              {head('graph', pill(g.status))}
              <div className={`dso${sel === g.connectorId ? ' on' : ''}`} data-k={`dso:${g.name}`} role="button" tabIndex={0} onClick={() => setSel(g.connectorId)}>
                <i className="dt c-obj" /><span className="nm">{graphItemsLabel(g.items) || '还没有映射'}</span>
                {g.items.length > 0 && <span className="bdo">{g.items.length} / {g.items.length}</span>}
              </div>
            </div>
          );
        }
        return (
          <div key={`s${g.name}`}>
            {head('graph', <a data-k="ds-bind" role="button" tabIndex={0} onClick={() => bind(g)}>绑定</a>)}
            <div className="dso off"><span className="nm" style={{ color: '#a1a1aa' }}>{g.suggestion.reason ?? g.suggestion.objects?.join('、')}</span></div>
          </div>
        );
      })}
    </div>
  );
}

const TTag = ({ t, tags, label }: { t: string; tags: Map<string, number>; label: string }) => <span className={`ttag t${tags.get(t) ?? 5}`}>{label}</span>;

// ---------- middle: all objects → tables ----------
function MapView({ m, schema, fresh, setSel, running }: { m: Mapping; schema: ConnectorSchema | null; fresh: Set<string>; setSel: (s: string | null) => void; running: boolean }) {
  const tables = mapTables(m, schema);
  const oy = (i: number) => 26 + i * 54;
  const ty = (i: number) => 14 + i * 40;
  const paths: React.ReactNode[] = [];
  let freshIndex = 0;
  m.objects.forEach((o, i) => {
    if (!isConfigured(o)) return;
    const isFresh = fresh.has(o.key);
    const k = isFresh ? freshIndex++ : 0;
    for (const t of o.tables) {
      const j = tables.findIndex((x) => x.name === t.name);
      if (j < 0) continue;
      const style: CSSProperties | undefined = isFresh ? { strokeDasharray: 260, animation: `om-draw .5s cubic-bezier(.33,1,.68,1) ${k * 0.4}s both`, ['--len' as string]: 260 } : undefined;
      paths.push(<path key={`${o.key}-${t.name}`} d={`M150 ${oy(i)} C 220 ${oy(i)} 230 ${ty(j) + 15} 300 ${ty(j) + 15}`} fill="none" stroke={o.origin === 'ai' ? '#2563eb' : '#9db8ee'} strokeWidth="1.6" style={style} />);
    }
  });
  const list = issues(m);
  const open = list.filter((x) => !x.done);
  const pending = open.filter((x) => !x.missing).length;
  const missing = open.filter((x) => x.missing).length;
  const origin = m.log[0]?.origin;
  const by = origin === 'chat' ? '对话中由 AI 配置' : origin === 'ai' ? 'AI 自动配置' : origin ? '手动配置' : '';
  // the review list shows once everything is configured and no auto-configuration is still running
  const done = allConfigured(m) && !running;
  return (
    <div className="dmc" data-k="dsmap">
      <div className="dh"><b>对象和表</b><span className="sp" /><span className="lg"><i style={{ background: '#9db8ee' }} />对话中配的<i style={{ background: '#2563eb', marginLeft: 10 }} />刚配的</span></div>
      <div className="mapc">
        <svg className="edges" viewBox="0 0 520 340" style={{ width: 520, height: 340 }}>{paths}</svg>
        {m.objects.map((o, i) => (
          <div key={o.key} className={`mo${isConfigured(o) ? '' : ' off'}`} style={{ top: oy(i) - 15 }} role="button" tabIndex={0} onClick={() => setSel(o.key)}>{o.key}</div>
        ))}
        {tables.map((t, j) => (
          <div key={t.name} className={`mt2${t.used ? '' : ' off'}`} style={{ top: ty(j) }}><code>{t.name}</code><span>{tableLabel(m, t.name, schema)}</span></div>
        ))}
      </div>
      {done ? (
        <div className="dssum" data-k="dssum" style={fresh.size ? inStyle() : undefined}>
          <div className="sh">
            <b>{m.summary.attributes.mapped}</b> / {m.summary.attributes.total} 个属性已对上<span className="sp" />
            {pending > 0 && <span className="bdw">{pending} 处待确认</span>}
            {missing > 0 && <span className="bdx">{missing} 个没有字段</span>}
            {open.length === 0 && <span className="bdo">都已处理</span>}
          </div>
          {list.map((x) => (
            <div className="si" key={`${x.object}${x.kind}${x.key}`} data-k={`dso:${x.object}`} role="button" tabIndex={0} onClick={() => setSel(x.object)}>
              {x.done ? <span style={{ color: '#16a34a', display: 'flex' }}><Icon name="check" style={{ width: 13, height: 13 }} /></span> : <Icon name="cross" style={{ width: 13, height: 13, color: x.missing ? '#c9373c' : '#d97706' }} />}
              {x.text}<span className="sp" />
              <span className="sc" style={x.done ? { color: '#16a34a' } : x.missing ? { color: '#71717a' } : undefined}>{x.done ? x.doneText : x.score}</span>
            </div>
          ))}
        </div>
      ) : (
        <div className="dssum">
          <div className="sh">已配 <b>{m.summary.objects.configured}</b> / {m.summary.objects.total} 个对象 · <b>{m.summary.attributes.mapped}</b> / {m.summary.attributes.total} 个属性<span className="sp" /><span style={{ color: '#71717a', fontSize: 12 }}>{by}</span></div>
        </div>
      )}
    </div>
  );
}

// ---------- middle: one object ----------
function detailTops(n: number): number[] {
  if (n === 1) return [52];
  return Array.from({ length: n }, (_, i) => 4 + i * 96);
}

function ObjectView({ m, o, tags, schema, editor, setEditor, patch, test, testing }: {
  m: Mapping; o: MappingObject; tags: Map<string, number>; schema: ConnectorSchema | null; editor: Editor | null;
  setEditor: (e: Editor | null) => void; patch: (ops: MappingOp[]) => void; test: () => void; testing: boolean;
}) {
  const primary = o.tables.find((t) => t.role === 'primary') ?? o.tables[0];
  const details = o.tables.filter((t) => t !== primary);
  const tops = detailTops(details.length);
  const diaH = details.length ? Math.max(170, tops[tops.length - 1] + 70) : 96;
  const lbl = (t: MappingTable) => t.label ?? tableLabel(m, t.name, schema);
  const rows = o.attributes;
  const editIdx = editor?.kind === 'field' ? rows.findIndex((a) => a.key === editor.attribute) : -1;

  const joinChip = (t: MappingTable, i: number) => {
    const j = t.join;
    if (!j) return null;
    const endY = tops[i] + 30;
    const startY = 60 + i * 10;
    const up = endY < startY;
    const pending = j.status === 'pending';
    const human = j.status === 'manual' || j.status === 'confirmed';
    const choosable = Boolean(j.candidates?.length);
    const cls = pending ? 'warn' : human ? 'man' : '';
    const onClick = choosable ? () => setEditor(editor?.kind === 'join' && editor.table === t.name ? null : { kind: 'join', object: o.key, table: t.name }) : undefined;
    return (
      <div key={`c${t.name}`} className={`jkc ${cls}`} style={{ left: up ? 204 : 198, top: up ? endY - 12 : endY - 26 }} data-k={choosable ? 'jk' : undefined} role={choosable ? 'button' : undefined} onClick={onClick}>
        {joinLabel(m, o, j)} <em>{human ? '人工' : `AI ${(j.confidence ?? 0).toFixed(2)}`}</em>{choosable && <Icon name="down" style={{ width: 11, height: 11 }} />}
      </div>
    );
  };
  const joinMenu = () => {
    if (editor?.kind !== 'join') return null;
    const i = details.findIndex((t) => t.name === editor.table);
    const t = details[i];
    if (!t?.join) return null;
    const options = [{ from: t.join.from, to: t.join.to, confidence: t.join.confidence, label: joinLabel(m, o, t.join) }, ...(t.join.candidates ?? []).map((c) => ({ ...c, label: c.label ?? joinLabel(m, o, c) }))]
      .sort((a, b) => (b.confidence ?? 0) - (a.confidence ?? 0));
    const top = tops[i] + 34;
    return (
      <div className="fsel jks" style={{ left: 150, top, width: 330 }}>
        {options.map((c) => {
          const on = c.from.join() === t.join?.from.join() && c.to.join() === t.join?.to.join();
          return (
            <div key={joinText(c)} className={`op${on ? ' on' : ''}`} data-k={`jko:${c.label}`} role="button" tabIndex={0}
              onClick={() => { setEditor(null); if (!on) patch([{ op: 'set_join', object: o.key, table: t.name, join: { from: c.from, to: c.to } }]); }}>
              {joinText(c)}<span className="sc">{c.label} · AI {(c.confidence ?? 0).toFixed(2)}</span>
            </div>
          );
        })}
      </div>
    );
  };
  const fieldMenu = () => {
    if (editor?.kind !== 'field' || editIdx < 0) return null;
    const a = rows[editIdx];
    const top = 50 + diaH + 24 + (editIdx + 1) * 36;
    let options: { table: string; column: string; confidence?: number }[] = a.candidates ?? [];
    if (editor.missing || !options.length) {
      options = o.tables.flatMap((t) => (schema?.tables?.find((x) => x.name === t.name)?.columns ?? []).map((c) => ({ table: t.name, column: c.name })));
    }
    return (
      <div className="fsel" style={{ left: 250, top }}>
        {options.map((c) => {
          const on = c.table === a.table && c.column === a.column;
          return (
            <div key={`${c.table}.${c.column}`} className={`op${on ? ' on' : ''}`} data-k={`rfo:${c.column}`} role="button" tabIndex={0}
              onClick={() => {
                setEditor(null);
                patch([on ? { op: 'confirm', object: o.key, attribute: a.key } : { op: 'set_attribute', object: o.key, attribute: a.key, table: c.table, column: c.column }]);
              }}>
              {c.table}.{c.column}{c.confidence != null && <span className="sc">AI {c.confidence.toFixed(2)}</span>}
            </div>
          );
        })}
      </div>
    );
  };

  const rels = m.relations.filter((r) => r.source === o.key);
  return (
    <div className="dmc" data-k="dsobj">
      <div className="dh">
        <b>{o.key}</b>{o.identity && <span className="idk">标识 <code>{o.identity}</code></span>}<span className="sp" />
        {isConfigured(o) && <Tap className="btn sm" k="ds-test" onClick={test}>{testing ? <Spin /> : <Icon name="play" style={{ width: 12, height: 12 }} />}试查</Tap>}
      </div>
      {!primary && <div className="tdia sm" data-k="dstab"><div className="empty2" style={{ minHeight: 0 }}>还没配表，点「AI 自动配置」</div></div>}
      {primary && details.length > 0 && (
        <div className="tdia" data-k="dstab" style={{ height: diaH }}>
          <svg className="edges" viewBox={`0 0 540 ${diaH}`} style={{ width: 540, height: diaH }}>
            {details.map((t, i) => {
              const endY = tops[i] + 30;
              const startY = 60 + i * 10;
              const warn = t.join?.status === 'pending';
              return <path key={t.name} d={`M182 ${startY} C 245 ${startY} 262 ${endY} 326 ${endY}`} fill="none" stroke={warn ? '#d97706' : '#a1a1aa'} strokeWidth="1.5" strokeDasharray={warn ? '5 4' : undefined} />;
            })}
          </svg>
          <div className="tbx main" style={{ left: 12, top: 30 }} data-k={`tb:${primary.name}`}><code>{primary.name}</code><b><TTag t={primary.name} tags={tags} label={lbl(primary)} />主表</b><i>{primary.grain}</i></div>
          {details.map((t, i) => (
            <div key={t.name} className="tbx" style={{ left: 326, top: tops[i] }} data-k={`tb:${t.name}`}><code>{t.name}</code><b><TTag t={t.name} tags={tags} label={lbl(t)} /></b><i>{detailLine(t)}</i></div>
          ))}
          {details.map(joinChip)}
          {joinMenu()}
        </div>
      )}
      {primary && details.length === 0 && (
        <div className="tdia sm" data-k="dstab"><div className="tbx main" style={{ left: 12, top: 16 }}><code>{primary.name}</code><b><TTag t={primary.name} tags={tags} label={lbl(primary)} />主表</b><i>{primary.grain ?? `一行一个${o.key}`}</i></div></div>
      )}
      <div className="dscroll">
      <div className="dsec2">属性</div>
      <table className="mt" data-k="dsattr">
        <tbody>
          {rows.map((a, idx) => {
            const editing = editIdx === idx;
            let field: React.ReactNode;
            if (a.table && a.column && a.status !== 'skipped') {
              field = <><TTag t={a.table} tags={tags} label={tableLabel(m, a.table, schema)} />{editing ? <span className="fbox">{a.column}<Icon name="down" style={{ width: 12, height: 12 }} /></span> : <code>{a.column}</code>}</>;
            } else field = a.status === 'skipped' ? <span className="mu">不接数据</span> : <span className="no">{isConfigured(o) ? '库里没有对应字段' : '还没配'}</span>;
            const src = statusSource(a.status, a.confidence);
            const pending = a.status === 'pending';
            const missing = a.status === 'missing' && isConfigured(o);
            const cls = pending ? (editing ? 'sel' : 'warn') : missing ? 'warn' : '';
            return (
              <tr key={a.key} className={cls} data-k={`dsr:${a.key}`}>
                <td className="o">{a.key}</td>
                <td className="f">{field}</td>
                <td>{src && <span className={`sr ${src.cls}`}>{src.text}</span>}</td>
                <td className="ac">
                  {pending && <>
                    <span data-k={`dsok:${a.key}`} role="button" tabIndex={0} onClick={() => patch([{ op: 'confirm', object: o.key, attribute: a.key }])}>确认</span>
                    <span data-k={`dse:${a.key}`} role="button" tabIndex={0} onClick={() => setEditor(editing ? null : { kind: 'field', object: o.key, attribute: a.key, missing: false })}>改</span>
                  </>}
                  {missing && <>
                    <span role="button" tabIndex={0} onClick={() => setEditor(editing ? null : { kind: 'field', object: o.key, attribute: a.key, missing: true })}>指定</span>
                    <span data-k="ds-skip" role="button" tabIndex={0} onClick={() => patch([{ op: 'skip', object: o.key, attribute: a.key }])}>不接数据</span>
                  </>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {rels.length > 0 && <div className="dsec2">关系</div>}
      {rels.map((r) => {
        const src = statusSource(r.status ?? 'auto', r.confidence);
        return (
          <div className="relr" key={`${r.label}${r.target}`} data-k={`dsrel:${r.label}`}>
            <b>{r.label} →</b>{r.target}<code>{relationText(r.join)}</code>{src && <span className={`sr ${src.cls}`}>{src.text}</span>}
          </div>
        );
      })}
      </div>
      {fieldMenu()}
    </div>
  );
}

function GraphMap({ g }: { g: Extract<DsGroup, { kind: 'graph' }> }) {
  return (
    <div className="dmc" data-k="dsobj">
      <div className="dh"><b>{g.name}</b><span className="idk">{g.typeLabel} · 各版本共用</span><span className="sp" /></div>
      <table className="mt" style={{ marginTop: 6 }}>
        <tbody>
          {g.items.map((it) => (
            <tr key={`${it.object}${it.part ?? ''}${it.target}`} style={inStyle(0, 0.3, 4)}>
              <td className="o">{it.part ? `${it.object} · ${it.part}` : it.object}</td>
              <td className="f"><span className="ttag t5">{it.kind === 'node' ? '节点' : '关系'}</span><code>{it.target}</code></td>
              <td><span className="sr ai">AI {(it.confidence ?? 0).toFixed(2)}</span></td><td />
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ---------- right ----------
function StepRow({ label, s }: { label: string; s?: StepState }) {
  if (!s) return <div className="air todo"><span className="o" />{label}</div>;
  const done = s.state === 'done';
  return (
    <div className="air" style={inStyle(0, 0.25, 4)}>
      <span className={done ? 'ok' : s.state === 'failed' ? 'wa' : ''} style={{ display: 'flex', width: 14 }}>{done ? <Icon name="check" /> : s.state === 'failed' ? <Icon name="cross" /> : <Spin />}</span>
      {label}<span className="r">{done ? s.result ?? '' : ''}</span>
    </div>
  );
}

function Side({ m, ctx, sel, selObject, graphGroup, job, trial, editor, tags, schema, mainConn }: {
  m: Mapping; ctx: PkgCtx; sel: string | null; selObject: MappingObject | null; graphGroup?: Extract<DsGroup, { kind: 'graph' }>;
  job: JobView | null; trial: Trial | null; editor: Editor | null; tags: Map<string, number>; schema: ConnectorSchema | null; mainConn: string | null;
}) {
  if (graphGroup) {
    const steps = job?.connectorId === graphGroup.connectorId ? job : null;
    if (steps) {
      return (
        <>
          <div className="wt"><b>AI 自动配置</b><span className="sp" /></div>
          <div className="wmeta">新连接器接入后自动运行</div>
          {GRAPH_STEPS.map(([id, label]) => <StepRow key={id} label={label} s={steps.steps[id]} />)}
        </>
      );
    }
    return <LogPanel m={m} />;
  }
  if (trial?.kind === 'all') return <TrialAll res={trial.res} />;
  if (editor?.kind === 'field' && selObject && !editor.missing) {
    return <FieldPanel m={m} o={selObject} attribute={editor.attribute} schema={schema} connectorId={selObject.connector_id ?? mainConn} />;
  }
  if (trial?.kind === 'one' && selObject && trial.object === selObject.key) return <TrialOne m={m} o={selObject} res={trial.res} tags={tags} />;
  if (selObject && isConfigured(selObject)) return <NotesPanel m={m} o={selObject} />;
  if (job && !job.connectorId && !sel) {
    return (
      <>
        <div className="wt"><b>AI 自动配置</b><span className="sp" />{job.finished ? <span className="pill">完成</span> : <span className="pill run"><Spin />进行中</span>}</div>
        <div className="wmeta">{job.scope || ctx.pkg.name}</div>
        <div style={{ marginTop: 10 }}>{REL_STEPS.map(([id, label]) => <StepRow key={id} label={label} s={job.steps[id]} />)}</div>
      </>
    );
  }
  return <LogPanel m={m} />;
}

function LogPanel({ m }: { m: Mapping }) {
  const left = m.objects.filter((o) => !isConfigured(o)).map((o) => o.key);
  return (
    <>
      <div className="wt"><b>配置记录</b><span className="sp" /></div>
      {m.log.slice(0, 6).map((l, i) => (
        <div className="air" key={`${l.at}${i}`}><span className="ok"><Icon name="check" /></span>{mmdd(l.at)} {hhmm(l.at)} · {l.text}</div>
      ))}
      {left.length > 0 && <div className="air"><span className="o" />{left.join('、')}还没配</div>}
    </>
  );
}

function NotesPanel({ m, o }: { m: Mapping; o: MappingObject }) {
  const notes = o.notes?.length
    ? o.notes
    : o.tables.map((t) => {
      const label = t.label ?? t.name;
      if (t.role === 'primary') return { status: 'ok' as const, text: `${label}：${t.grain ?? ''}，作主表` };
      if (t.join?.status === 'pending') return { status: 'warn' as const, text: `${label}：按${joinLabel(m, o, t.join)}连，没有把握` };
      return { status: 'ok' as const, text: `${label}：按${t.join ? joinLabel(m, o, t.join) : '主键'}连` };
    });
  return (
    <>
      <div className="wt"><b>AI 怎么配的</b><span className="sp" /></div>
      <div className="wmeta">{o.key} · {cnCount(o.tables.length)}张表</div>
      {notes.map((n, i) => (
        <div className="air" key={i}><span className={n.status === 'ok' ? 'ok' : 'wa'}><Icon name={n.status === 'ok' ? 'check' : 'cross'} /></span>{n.text}</div>
      ))}
    </>
  );
}

function FieldPanel({ m, o, attribute, schema, connectorId }: { m: Mapping; o: MappingObject; attribute: string; schema: ConnectorSchema | null; connectorId: string | null }) {
  const api = useApi();
  const a = o.attributes.find((x) => x.key === attribute);
  const cands = a?.candidates ?? [];
  const table = cands[0]?.table ?? a?.table ?? '';
  const sameTable = cands.length > 0 && cands.every((c) => c.table === table);
  const st = schema?.tables?.find((t) => t.name === table);
  const id = st?.primary_key?.[0] ?? st?.columns[0]?.name ?? '';
  const cols = [id, ...cands.map((c) => c.column)].filter(Boolean);
  const sample = useLoad<Sample | null>(connectorId && table ? `sample:${connectorId}:${table}:${cols.join(',')}` : null, () => api.sample(connectorId as string, table, cols, 5));
  const comment = (c: string) => st?.columns.find((x) => x.name === c)?.comment ?? '';
  return (
    <>
      <div className="wt"><b>{attribute}</b><span className="tp obj">{o.key}</span><span className="sp" /></div>
      <div className="wmeta">{cnCount(cands.length)}个候选字段{sameTable ? `，都在${tableLabel(m, table, schema)}里` : ''}</div>
      <div className="lbl">字段注释</div>
      <div className="sm2">{cands.map((c, i) => <span key={c.column}>{i > 0 && <br />}<code>{c.column}</code> {comment(c.column)}</span>)}</div>
      <div className="lbl">样例数据 · {table} 前 5 行</div>
      <table className="smp">
        <tbody>
          <tr>{cols.map((c) => <th key={c} className={c === a?.column ? 'hit' : undefined}>{c}</th>)}</tr>
          {(sample.data?.rows ?? []).map((r, i) => <tr key={i}>{cols.map((c) => <td key={c} className={c === a?.column ? 'hit' : undefined}>{String(r[c] ?? '')}</td>)}</tr>)}
        </tbody>
      </table>
      {cands[0]?.reason && <div className="sm2" style={{ marginTop: 10 }}>{cands[0].reason}</div>}
    </>
  );
}

function trialTime(res: MappingTest): string {
  return res.sample_at ? `${mmdd(res.sample_at)} ${hhmm(res.sample_at)}` : '';
}

function TrialOne({ m, o, res, tags }: { m: Mapping; o: MappingObject; res: MappingTest; tags: Map<string, number> }) {
  const r: TestResult | undefined = res.results.find((x) => x.object === o.key) ?? res.results[0];
  if (!r) return null;
  const bad = fanoutRows(r, o.identity);
  const doubtful = o.tables.find((t) => t.join?.candidates?.length);
  const how = doubtful?.join ? `${doubtful.label ?? doubtful.name}按${joinLabel(m, o, doubtful.join)}连` : '';
  const fan = r.problems?.find((p) => p.kind === 'fanout');
  const okText = r.summary ?? `${new Set(r.rows.map((x) => String(x[r.columns[0]?.name ?? ''] ?? ''))).size} 个${o.key}各 1 行，${cnCount(o.tables.length)}张表拼进同一行`;
  const t0 = 0.3;
  return (
    <>
      <div className="wt"><b>试查 · {res.sample_label ? `${res.sample_label}的` : ''}{o.key}</b><span className="sp" /></div>
      <div className="wmeta">{[trialTime(res), how, r.elapsed_ms != null ? `${r.elapsed_ms} ms` : ''].filter(Boolean).join(' · ')}</div>
      <table className="smp tq">
        <tbody>
          <tr>{r.columns.map((c) => <th key={c.name}>{c.table && <TTag t={c.table} tags={tags} label={tableLabel(m, c.table)} />}<br />{c.name}</th>)}</tr>
          {r.rows.map((row, i) => (
            <tr key={i} className={bad.has(i) ? 'bad' : ''} style={inStyle(t0 + i * 0.12, 0.2, 3)}>{r.columns.map((c) => <td key={c.name}>{String(row[c.name] ?? '')}</td>)}</tr>
          ))}
        </tbody>
      </table>
      {fan || !r.ok ? (
        <div className="tres bad" style={inStyle(1.6)}><Icon name="cross" />{fan?.detail ?? r.problems?.[0]?.detail ?? '试查没通过'}</div>
      ) : (
        <div className="tres ok" style={inStyle(1.6)}><Icon name="check" />{okText}</div>
      )}
    </>
  );
}

function TrialAll({ res }: { res: MappingTest }) {
  const failed = res.results.filter((r) => !r.ok);
  const meta = [res.sample_label, res.sample_at ? mmdd(res.sample_at) : '', '每个对象查一次'].filter(Boolean).join(' · ');
  return (
    <>
      <div className="wt"><b>整体试查</b><span className="sp" /></div>
      <div className="wmeta">{meta}</div>
      <div style={{ marginTop: 10 }}>
        {res.results.map((r, i) => (
          <div className="air" key={r.object} style={inStyle(i * 0.26, 0.25, 4)}>
            <span className={r.ok ? 'ok' : 'wa'}><Icon name={r.ok ? 'check' : 'cross'} /></span>{r.object}
            <span className="r">{r.ok ? `${r.row_count} 行` : r.problems?.[0]?.detail ?? '有问题'}</span>
          </div>
        ))}
      </div>
      {failed.length === 0
        ? <div className="tres ok" style={inStyle(1.8)}><Icon name="check" />{res.results.length} 个对象全部通过</div>
        : <div className="tres bad" style={inStyle(1.8)}><Icon name="cross" />{failed.length} 个对象没通过</div>}
    </>
  );
}

