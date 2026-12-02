// 血缘 (ontology-package/v1 §6): sources on the left, entries by type on the
// right, bundles whose width follows the number of links, the selected entry's
// sources in blue; quotes and version history on the right; "请建模补出处".

import { useMemo, useState } from 'react';
import type { EntryType, Lineage, LineageDetail, LineageGroup, Provenance } from '../api/types.ts';
import { navigate, openSource } from '../host.ts';
import { entryType, fileKind, firstChar, pageLabel, provenancePrompt, TYPE_CLS, TYPE_DIR, TYPE_LABEL } from '../logic/format.ts';
import { curvePath, docsOf, layoutLineage, type DocRef } from '../logic/lineageLayout.ts';
import { packageKbs, type KbRef } from '../logic/sources.ts';
import { Fi, Kt, Spin, Tap, TBtn } from '../ui/common.tsx';
import { Icon } from '../ui/Icon.tsx';
import { useApi, useLoad } from '../ui/load.ts';
import { normalizeEntryId } from './Graph.tsx';
import type { PkgCtx } from './PackagePage.tsx';

type Mode = 'entry' | 'doc';

export function LineageTab({ ctx }: { ctx: PkgCtx }) {
  const api = useApi();
  const [mode, setMode] = useState<Mode>('entry');
  const [onlyMissing, setOnlyMissing] = useState(false);
  const [source, setSource] = useState<string | null>(null);
  const [srcOpen, setSrcOpen] = useState(false);
  const [doc, setDoc] = useState<DocRef | null>(null);
  const [expandedType, setExpandedType] = useState<EntryType | null>(null);
  const lin = useLoad(`p:${ctx.pid}:${ctx.ver}:lineage:${source ?? ''}`, () => api.lineage(ctx.pid, ctx.ver, source), { keep: true });
  // nothing selected: the first entry this version changed, so its history is worth reading
  const diff = useLoad(ctx.route.sel ? null : `p:${ctx.pid}:${ctx.ver}:diff:`, () => api.diff(ctx.pid, ctx.ver));
  const data = lin.data;
  const fallback = useMemo(() => {
    const changes = diff.data?.changes ?? [];
    const c = changes.find((x) => x.op === 'modify') ?? changes.find((x) => x.op === 'add');
    if (c) return `${c.type}:${c.key}`;
    return data?.entries.find((g) => g.entries.length)?.entries[0]?.id ?? data?.no_provenance.entries[0]?.id ?? null;
  }, [diff.data, data]);
  const sel = normalizeEntryId(ctx.route.sel) ?? (diff.loading ? null : fallback);
  const detail = useLoad(sel ? `p:${ctx.pid}:${ctx.ver}:lin:${sel}` : null, () => api.lineageEntry(ctx.pid, ctx.ver, sel as string), { keep: true });
  const shownDetail = detail.data && detail.data.entry.id === sel ? detail.data : undefined;
  const selType = sel ? entryType(sel) : null;
  const typeOpen = expandedType ?? (sel && !data?.no_provenance.entries.some((e) => e.id === sel) ? selType : null);

  const select = (id: string, fromType?: EntryType) => {
    if (fromType) setExpandedType(fromType);
    else if (!expandedType && selType && sel && !data?.no_provenance.entries.some((e) => e.id === sel)) setExpandedType(selType);
    ctx.move({ sel: id }, { replace: true });
  };
  const setFilter = (missing: boolean) => {
    setOnlyMissing(missing);
    const first = data?.no_provenance.entries[0];
    if (missing && first) select(first.id);
  };

  const docTargets = useMemo(() => (doc && data ? data.links.filter((l) => l.source_doc === doc.id).map((l) => l.entry_id) : []), [doc, data]);
  const layout = useMemo(() => {
    if (!data) return null;
    if (mode === 'doc') {
      const types = [...new Set(docTargets.map(entryType))];
      return layoutLineage({ data, docs: doc ? [doc] : [], targets: docTargets, expanded: types, onlyMissing });
    }
    return layoutLineage({
      data, docs: docsOf(shownDetail?.sources ?? []), targets: sel ? [sel] : [], expanded: typeOpen ? [typeOpen] : [], onlyMissing,
    });
  }, [data, mode, doc, docTargets, shownDetail, sel, typeOpen, onlyMissing]);

  const total = ctx.versions.find((v) => v.version === ctx.ver)?.counts;
  const all = total ? (total.objects ?? 0) + (total.operations ?? 0) + (total.rules ?? 0) + (total.metrics ?? 0) + (total.scripts ?? 0) : 0;
  const missingCount = data?.no_provenance.count ?? 0;
  const fade = (warn: boolean) => (onlyMissing && !warn ? { opacity: 0.35 } : undefined);
  const groups = data?.sources ?? [];

  return (
    <>
      <div className="trace">
        <div className="seg2">
          <Tap className={mode === 'entry' ? 'on' : ''} k="lm:entry" onClick={() => setMode('entry')}>按条目</Tap>
          <Tap className={mode === 'doc' ? 'on' : ''} k="lm:doc" onClick={() => setMode('doc')}>按资料</Tap>
        </div>
        <div className="seg" style={{ margin: '0 0 0 8px' }}>
          <Tap className={onlyMissing ? '' : 'on'} k="lf:all" onClick={() => setFilter(false)}>全部 <em>{all}</em></Tap>
          <Tap k="lf:none" style={onlyMissing ? { background: '#b26a00', color: '#fff' } : { background: '#fff3e0', color: '#b26a00' }} onClick={() => setFilter(true)}>
            无出处 <em style={onlyMissing ? { color: '#fff', opacity: 0.8 } : undefined}>{missingCount}</em>
          </Tap>
        </div>
        <span className="sp" />
        <div className="rel">
          <Tap className="ssel" onClick={() => setSrcOpen(!srcOpen)}>{groups.find((g) => g.id === source)?.name ?? '全部来源'}<Icon name="down" /></Tap>
          {srcOpen && (
            <div className="pop2" style={{ right: 0, top: 36 }}>
              <div className={`op${source ? '' : ' on'}`} role="button" tabIndex={0} onClick={() => { setSource(null); setSrcOpen(false); }}>全部来源</div>
              {(lin.data && !source ? lin.data.sources : groups).map((g) => (
                <div key={g.id} className={`op${g.id === source ? ' on' : ''}`} role="button" tabIndex={0} onClick={() => { setSource(g.id); setSrcOpen(false); }}>
                  {g.name}<span className="sc">{g.kind === 'connector' ? `${g.tables ?? g.items.length} 张表` : `${g.documents ?? g.items.length} 份`}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
      <div className="split pane" style={{ marginTop: 14, gap: 24 }}>
        <div className="lin" data-k="lcanvas">
          {layout && data && (
            <>
              <svg className="edges" viewBox="0 0 616 668" style={{ width: 616, height: 668 }}>
                {layout.curves.filter((c) => !c.selected).map((c, i) => <path key={`b${i}`} d={curvePath(c)} fill="none" stroke={c.color} strokeWidth={c.width} strokeDasharray={c.dashed ? '5 4' : undefined} strokeLinecap="round" />)}
                {layout.curves.filter((c) => c.selected).map((c, i) => <path key={`s${i}`} d={curvePath(c)} fill="none" stroke={c.color} strokeWidth={c.width} strokeLinecap="round" />)}
              </svg>
              <LeftColumn data={data} layout={layout} mode={mode} doc={doc} fade={fade} onDoc={(d) => setDoc(d)} />
              {layout.blocks.map((b) => {
                const warn = b.type === 'none';
                return (
                  <div key={b.key} className={`blk${warn ? ' warn' : ''}`} style={{ left: 392, top: b.top, ...(warn ? (onlyMissing ? { boxShadow: '0 0 0 4px #fdecc8' } : undefined) : fade(false)) }}>
                    <div className="bh" role="button" tabIndex={0} onClick={() => !warn && setExpandedType(b.type === expandedType ? null : (b.type as EntryType))}>
                      {warn ? <Icon name="cross" style={{ width: 14, height: 14 }} /> : <i className={`dt c-${TYPE_CLS[b.type as EntryType] || 'ent'}`} />}
                      {warn ? '无出处' : TYPE_LABEL[b.type as EntryType]}
                      <em style={warn ? { color: '#b26a00' } : undefined}>{b.count}</em>
                    </div>
                    {b.rows.map((r) => {
                      const on = mode === 'entry' ? r.id === sel : docTargets.includes(r.id);
                      return (
                        <div key={r.id} className={`bi${on ? ' sel' : ''}`} data-k={`li:${r.title}`} role="button" tabIndex={0} onClick={() => { setMode('entry'); select(r.id, warn ? undefined : (b.type as EntryType)); }}>
                          {warn && <i className={`d c-${TYPE_CLS[r.type ?? entryType(r.id)] || 'ent'}`} />}{r.title}
                        </div>
                      );
                    })}
                    {b.expanded && b.more > 0 && <div className="bi mu">其余 {b.more} 条</div>}
                  </div>
                );
              })}
              <div className="legend">
                <span><svg width="22" height="8"><path d="M0 4h22" stroke="#2563eb" strokeWidth="2" /></svg>{mode === 'entry' ? '选中条目的出处' : '引用这份资料'}</span>
                <span><svg width="22" height="8"><path d="M0 4h22" stroke="#e4e4ea" strokeWidth="6" /></svg>其余（越粗越多）</span>
                <span><svg width="22" height="8"><path d="M0 4h22" stroke="#9fd0b5" strokeDasharray="4 3" strokeWidth="1.6" /></svg>数据映射</span>
              </div>
            </>
          )}
          {lin.error && <div className="empty2">{lin.error.message}</div>}
        </div>
        <div className="wside" data-k="lside">
          {mode === 'entry' && shownDetail && <EntryPanel d={shownDetail} ctx={ctx} groups={data?.sources} />}
          {mode === 'doc' && <DocPanel data={data} doc={doc} targets={docTargets} onEntry={(id) => { setMode('entry'); select(id); }} />}
        </div>
      </div>
    </>
  );
}

function LeftColumn({ data, layout, mode, doc, fade, onDoc }: {
  data: Lineage; layout: NonNullable<ReturnType<typeof layoutLineage>>; mode: Mode; doc: DocRef | null;
  fade: (warn: boolean) => { opacity: number } | undefined; onDoc: (d: DocRef) => void;
}) {
  const [openGroup, setOpenGroup] = useState<string | null>(null);
  return (
    <>
      {layout.left.map((item) => {
        if (item.kind === 'doc') {
          return (
            <div key={`d${item.id}`} className="ln hot" style={{ left: 12, top: item.center - 14, maxWidth: 250 }}>
              <Fi t={item.file} /><span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{item.title}</span>
            </div>
          );
        }
        if (item.kind === 'rest') {
          const g = data.sources.find((x) => x.id === item.groupId);
          const open = mode === 'doc' && openGroup === item.groupId;
          return (
            <div key={`r${item.groupId}`}>
              <div className="lgh mute" style={{ left: 22, top: item.top, ...fade(false) }} role="button" tabIndex={0} onClick={() => setOpenGroup(open ? null : item.groupId)}>
                <span className="cv"><Icon name={open ? 'down' : 'right'} /></span><b>其余 {item.count} 份</b>
              </div>
              {open && g && (
                <div className="pop2" style={{ left: 22, top: item.top + 28, maxHeight: 300, overflow: 'auto' }}>
                  {g.items.map((it) => (
                    <div key={it.id} className={`op${doc?.id === it.id ? ' on' : ''}`} role="button" tabIndex={0} onClick={() => { onDoc({ id: it.id, title: it.title, kind: g.kind === 'connector' ? 'table' : g.kind }); setOpenGroup(null); }}>
                      <Fi t={fileKind(it.title, g.kind === 'connector' ? 'sql' : 'pdf')} />{it.title}
                    </div>
                  ))}
                </div>
              )}
            </div>
          );
        }
        const g = data.sources.find((x) => x.id === item.id);
        const icon = item.groupKind === 'kb' ? <Kt cls="a" ch={firstChar(item.name)} /> : <span className="ic"><Icon name={item.groupKind === 'upload' ? 'paper' : 'db'} /></span>;
        const pick = () => {
          if (mode !== 'doc' || !g) return;
          setOpenGroup(openGroup === item.id ? null : item.id);
        };
        return (
          <div key={`g${item.id}`}>
            <div className="lgh" style={{ left: 16, top: item.top, ...fade(false) }} role="button" tabIndex={0} onClick={pick}>
              {icon}<b>{item.name}</b>{item.count} {item.unit}{item.collapsed && <span className="cv"><Icon name="right" /></span>}
            </div>
            {mode === 'doc' && openGroup === item.id && g && item.collapsed && (
              <div className="pop2" style={{ left: 16, top: item.top + 28, maxHeight: 300, overflow: 'auto' }}>
                {g.items.map((it) => (
                  <div key={it.id} className={`op${doc?.id === it.id ? ' on' : ''}`} role="button" tabIndex={0} onClick={() => { onDoc({ id: it.id, title: it.title, kind: g.kind === 'connector' ? 'table' : g.kind }); setOpenGroup(null); }}>
                    <Fi t={fileKind(it.title, g.kind === 'connector' ? 'sql' : 'pdf')} />{it.title}
                  </div>
                ))}
              </div>
            )}
          </div>
        );
      })}
    </>
  );
}

function quoteSource(p: Provenance): string {
  const at = pageLabel(p.doc);
  return at ? `${p.doc.title} · ${at}` : p.doc.title;
}

// how long 请建模补出处 waits for the package's knowledge bases when the lineage has not loaded yet
const KBS_WAIT_MS = 3000;

function EntryPanel({ d, ctx, groups }: { d: LineageDetail; ctx: PkgCtx; groups?: LineageGroup[] }) {
  const api = useApi();
  const [asking, setAsking] = useState(false);
  const t = d.entry.type;
  const path = d.entry.path ?? `${TYPE_DIR[t]}/${d.entry.title}.md`;
  // the knowledge bases the package's materials come from, to search for the source in; none when they cannot be
  // had in time (the request then goes with the package alone)
  const packageKbsNow = async (): Promise<KbRef[]> => {
    if (groups) return packageKbs(groups);
    let timer = 0;
    const late = new Promise<KbRef[]>((resolve) => { timer = window.setTimeout(() => resolve([]), KBS_WAIT_MS); });
    const loaded = api.lineage(ctx.pid, ctx.ver).then((l) => packageKbs(l.sources), () => []);
    return Promise.race([loaded, late]).finally(() => window.clearTimeout(timer));
  };
  // a modeling conversation on this package and version, with its knowledge bases, its composer holding the
  // request; the switch to the task page is the feedback (without a host the navigation says where to go)
  const askModeling = async () => {
    if (asking) return;
    setAsking(true);
    try {
      const kbs = await packageKbsNow();
      await navigate({
        kind: 'task', agent: 'kb-modeling', intent: 'build',
        package: { id: ctx.pkg.id, name: ctx.pkg.name, version: ctx.ver },
        ...(kbs.length ? { kbs } : {}),
        prompt: provenancePrompt({ type: t, title: d.entry.title, path }),
      });
    } finally {
      setAsking(false);
    }
  };
  const history = d.history ?? [];
  return (
    <>
      <div className="wt">
        <b>{d.entry.title}</b><span className={`tp ${TYPE_CLS[t]}`}>{TYPE_LABEL[t]}</span><span className="sp" />
        <TBtn icon="file" onClick={() => ctx.move({ tab: 'f', sel: path })}>文件</TBtn>
        <TBtn icon="graph" onClick={() => ctx.move({ tab: 'g', sel: d.entry.id })}>图谱</TBtn>
      </div>
      <div className="wmeta"><code>{path}</code></div>
      {d.summary && <div className="sm2">{t === 'object' ? d.summary : <b>{d.summary}</b>}</div>}
      {d.sources.length > 0 ? (
        <>
          <div className="lbl">出处（{d.sources.length}）</div>
          {d.sources.map((p, i) => (
            <div className="quote" key={`${p.anchor}${i}`}>
              {p.quote ?? p.doc.title}
              <div className="qsrc">
                <Fi t={fileKind(p.doc.title, 'pdf')} />{quoteSource(p)}
                {p.resolvable === false ? <span style={{ marginLeft: 'auto', color: '#b26a00' }}>原文已不在知识库</span> : <a role="button" tabIndex={0} onClick={() => openSource(p)}><Icon name="pin" />定位</a>}
              </div>
            </div>
          ))}
        </>
      ) : (
        <>
          <div className="noev"><Icon name="cross" style={{ width: 14, height: 14, verticalAlign: -2 }} /> 这一条在资料里没有找到依据。</div>
          <div style={{ marginTop: 12 }}>
            <Tap className="btn sm pri" k="ask-src" onClick={askModeling}>{asking ? <Spin /> : <Icon name="sparkle" style={{ width: 13, height: 13 }} />}请建模补出处</Tap>
          </div>
        </>
      )}
      {history.length > 1 && (
        <>
          <div className="lbl">版本</div>
          <div className="vt">
            {history.map((h, i) => (
              <span key={h.version} style={{ display: 'contents' }}>
                {i > 0 && <span className="to"><Icon name="right" /></span>}
                <span className={`v${h.version === ctx.ver || i === history.length - 1 ? ' on' : ''}`}>v{h.version}</span>
                <span className="n">{h.note}</span>
              </span>
            ))}
          </div>
        </>
      )}
    </>
  );
}

function DocPanel({ data, doc, targets, onEntry }: { data?: Lineage; doc: DocRef | null; targets: string[]; onEntry: (id: string) => void }) {
  if (!doc) return <div className="sm2" style={{ color: '#71717a' }}>在左侧来源里选一份资料，看哪些条目引用了它。</div>;
  const title = (id: string) => {
    for (const g of data?.entries ?? []) {
      const e = g.entries.find((x) => x.id === id);
      if (e) return e.title;
    }
    return id.slice(id.indexOf(':') + 1);
  };
  return (
    <>
      <div className="wt"><b>{doc.title}</b><span className="sp" /></div>
      <div className="wmeta">{data?.sources.find((g) => g.items.some((it) => it.id === doc.id))?.name}</div>
      <div className="lbl">引用它的条目（{targets.length}）</div>
      <div className="wl">
        {targets.map((id) => (
          <span key={id} className="wk" role="button" tabIndex={0} onClick={() => onEntry(id)}><i className={`d c-${TYPE_CLS[entryType(id)] || 'ent'}`} />{title(id)}</span>
        ))}
      </div>
    </>
  );
}
