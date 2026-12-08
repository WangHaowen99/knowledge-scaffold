// The conversation cards of ontology-agent/v1 §6.3, drawn as in the design prototype (task.js: modelStream,
// consumeStream, pathCard, answerHtml, evidenceCard). Each view is a function of the card state and the time;
// the entrance motion follows the times in the state (see timeline.ts).
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode, RefObject } from 'react';
import { FileBadge, Icon, Spin } from '../ui/icons';
import { age, at, clamp01, easeOut, enter, fade, shown, useNow } from '../ui/motion';
import type { Moment } from '../ui/motion';
import { appearAt, local, pace, settleAt } from './timeline';
import type { CardClock } from './timeline';
import { prepareAnswer, revealAnswer, stripMarkers } from './answerText';
import type { Segment } from './answerText';
import { changeRows, codeSpans, fileKind, provenanceLabel } from './format';
import type { ChangeRow } from './format';
import { layoutPath } from './path';
import type {
  AnswerState, Card, CheckState, Cite, DatasourceSetup, EvidenceChain, EvidenceNode, MaterialAnalysis,
  NodeType, OpenPackageState, PublishedLine, PublishState, QuestionState, ReasoningPath, StepsState,
} from './types';

export interface ViewProps<S> {
  card: Card<S>;
  clock: CardClock;
  /** fixed time for tests; the live clock otherwise */
  now?: number;
  act(actionId: string, args?: Record<string, unknown>): Promise<void>;
  enabled(actionId: string): boolean;
  /** evidence open in the drawer, for the highlighted label */
  openEvidenceId?: string | null;
  openEvidence(id: string): void;
  openPackage(target: { package_id?: string; version?: string; tab?: string; diff?: boolean }): void;
  /** a label for evidence the answer cites without one (its document and page); none in tests */
  evidenceLabel?(id: string): Promise<string>;
}

const PATH_COLOURS: Record<NodeType, string> = { object: '#2f6fe4', operation: '#e59a1a', rule: '#8b5cf6', metric: '#16a34a' };

function useClock(settle: number, fixed?: number): number {
  const ticking = useNow(fixed == null ? settle : 0);
  return fixed ?? ticking;
}

function Ok() {
  return <span className="kbo-ok"><Icon name="check" /></span>;
}

function ErrorLine({ error }: { error: string | null }) {
  return error ? <div className="kbo-err">{error}</div> : null;
}

/** Runs an action and keeps its error for the card to show. */
function useAction(act: ViewProps<unknown>['act']): [(id: string, args?: Record<string, unknown>) => void, string | null] {
  const [error, setError] = useState<string | null>(null);
  const run = (id: string, args?: Record<string, unknown>) => {
    setError(null);
    act(id, args).catch((err: unknown) => setError(err instanceof Error ? err.message : String(err)));
  };
  return [run, error];
}

// ---- shared pieces -----------------------------------------------------------------------------------------

export function CiteChip({ cite, hot, onOpen }: { cite: Cite; hot?: boolean; onOpen?: (id: string) => void }) {
  let mark: ReactNode;
  if (cite.kind === 'data') mark = <Icon name="db" />;
  else if (cite.kind === 'script') mark = <FileBadge kind={fileKind(cite.label) === 'md' ? 'py' : fileKind(cite.label)} />;
  else if (cite.kind === 'rule') mark = <i className="kbo-d kbo-c-rule" />;
  else mark = <FileBadge kind={cite.file || 'pdf'} />;
  const clickable = Boolean(cite.evidence_id && onOpen);
  return (
    <span
      className={`kbo-ct${hot ? ' kbo-hot' : ''}${clickable ? ' kbo-click' : ''}`}
      data-evidence={cite.evidence_id}
      onClick={clickable ? () => onOpen?.(cite.evidence_id as string) : undefined}
    >
      {mark}{cite.label}
    </span>
  );
}

function CardHead({ children }: { children: ReactNode }) {
  return <div className="kbo-mh">{children}</div>;
}

// ---- modeling ----------------------------------------------------------------------------------------------

export function MaterialAnalysisView({ card, clock, now: fixed }: ViewProps<MaterialAnalysis>) {
  const s = card.state;
  const appear = appearAt(clock, s);
  const now = useClock(appear + 2800, fixed);
  const p = appear === -Infinity ? 1 : easeOut((age(appear, now) - 0.2) / 2.4);
  return (
    <div className="kbo-mcard" style={enter(appear, now)}>
      <CardHead>
        资料分析<em>{s.summary}</em><span className="kbo-sp" />
        {s.done ? <span className="kbo-pill">完成</span> : <span className="kbo-pill kbo-run"><Spin />进行中</span>}
      </CardHead>
      {(s.groups || []).map((group) => (
        <div className="kbo-mrow" key={group.name}>
          <span className="kbo-fo"><Icon name="folder" /></span>
          <span className="kbo-nm">{group.name}</span>
          <span className={`kbo-bar${p >= 1 ? ' kbo-settled' : ''}`}>
            <i style={{ width: `${(group.total ? (group.used / group.total) * 100 * p : 0).toFixed(1)}%` }} />
          </span>
          <span className="kbo-n"><b>{Math.round(group.used * p)}</b> / {group.total}</span>
        </div>
      ))}
    </div>
  );
}

/** How long an open question has waited for the user: the run stands still meanwhile, and Swarm's timer does not
 * say so. "" for a card replayed from history. */
export function waitingWords(asked: string | undefined, now: number, live: boolean): string {
  const since = Date.parse(asked || '');
  if (!live || Number.isNaN(since)) return '';
  const minutes = Math.floor((now - since) / 60_000);
  return minutes >= 1 ? `等你确认 · 已等 ${minutes} 分钟` : '等你确认';
}

function useMinuteTick(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return undefined;
    const timer = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(timer);
  }, [active]);
  return now;
}

export function QuestionView({ card, clock, now: fixed, act, enabled }: ViewProps<QuestionState>) {
  const s = card.state;
  const appear = appearAt(clock, s);
  const closed = Boolean(s.answered || s.withdrawn);
  // once answered (or dropped) the card folds into one line; a click opens it again
  const closedAt = useFirstSeen(closed, clock);
  const now = useClock(Math.max(appear + 400, closedAt == null ? 0 : closedAt + 700), fixed);
  const recommended = (s.options || []).find((option) => option.recommended)?.id;
  const [picked, setPicked] = useState<string | undefined>(s.selected ?? recommended);
  const [unfolded, setUnfolded] = useState(false);
  const waiting = waitingWords(s.t, useMinuteTick(clock.live && !closed), clock.live && !closed);
  useEffect(() => {
    if (s.selected) setPicked(s.selected);
  }, [s.selected]);
  const [run, error] = useAction(act);
  const choose = (id: string) => {
    if (closed) return;
    setPicked(id);
    if (enabled('select')) run('select', { option_id: id });
  };
  if (closedAt != null && shown(closedAt, now, 0.6) && !unfolded) {
    const chosen = s.withdrawn ? '' : (s.options || []).find((option) => option.id === (s.selected ?? picked))?.label;
    return (
      <div className="kbo-sumline kbo-qsum" role="button" style={enter(closedAt, now, 0.6)} onClick={() => setUnfolded(true)}>
        {s.withdrawn ? <span className="kbo-mu">已失效</span> : <Ok />}
        <span className="kbo-qsum-t">{s.title}</span>
        {chosen ? <span className="kbo-qsum-a">{chosen}</span> : null}
        <span className="kbo-mu" style={{ display: 'flex' }}><Icon name="down" /></span>
      </div>
    );
  }
  return (
    <div className="kbo-mcard" style={enter(appear, now)}>
      <div className="kbo-dq">
        <div className="kbo-qt">{s.title}</div>
        {s.background || s.cite ? (
          <div className="kbo-qq">
            {s.background}
            {s.cite?.doc ? <CiteChip cite={{ kind: 'source', label: provenanceLabel(s.cite), file: fileKind(s.cite.doc.title) }} /> : null}
          </div>
        ) : null}
        {(s.options || []).map((option) => (
          <div key={option.id} className={`kbo-opt${picked === option.id && !s.withdrawn ? ' kbo-on' : ''}`} onClick={() => choose(option.id)}>
            <span className="kbo-rdo" />{option.label}{option.recommended ? <span className="kbo-rcm">推荐</span> : null}
          </div>
        ))}
        <div className="kbo-act">
          {s.answered ? (
            <span className="kbo-done-line" style={{ margin: 0 }}><Ok />已确认</span>
          ) : s.withdrawn ? (
            <span className="kbo-done-line kbo-gone" style={{ margin: 0 }}>已失效</span>
          ) : (
            <>
            {waiting ? <span className="kbo-wait">{waiting}</span> : null}
            <span
              className={`kbo-btn kbo-sm kbo-pri${picked && enabled('answer') ? '' : ' kbo-dis'}`}
              onClick={() => picked && enabled('answer') && run('answer', { option_id: picked })}
            >确认</span>
            </>
          )}
        </div>
        <ErrorLine error={error} />
      </div>
    </div>
  );
}

export function CheckView({ card, clock, now: fixed }: ViewProps<CheckState>) {
  const s = card.state;
  const appear = appearAt(clock, s);
  const now = useClock(appear + 400, fixed);
  return (
    <div className="kbo-mcard kbo-chkcard" style={enter(appear, now)}>
      <CardHead>
        校验<em>发布前检查</em><span className="kbo-sp" />
        <span className={s.passed ? 'kbo-pill' : 'kbo-pill kbo-bad'}>{s.passed ? '通过' : '未通过'}</span>
      </CardHead>
      {(s.items || []).map((item) => (
        <div className="kbo-chk" key={item.id}>
          {item.status === 'ok' ? <Ok /> : (
            <span className={item.status === 'fail' ? 'kbo-bad' : 'kbo-wa'}><Icon name="cross" /></span>
          )}
          {item.label}<span className="kbo-r">{item.value}</span>
        </div>
      ))}
    </div>
  );
}

const COUNT_NAMES: Array<['objects' | 'operations' | 'rules' | 'metrics', string]> = [
  ['objects', '对象'], ['operations', '操作'], ['rules', '规则'], ['metrics', '指标'],
];

function signed(value: number): string {
  return value > 0 ? `+${value}` : String(value);
}

const CHANGE_TAGS: Record<ChangeRow['op'], [string, string]> = { add: ['kbo-add', '新增'], modify: ['kbo-mod', '修改'], remove: ['kbo-rm', '删除'] };

function ChangeList({ rows, total }: { rows: ChangeRow[]; total?: number }) {
  const more = (total ?? 0) - rows.length;
  return (
    <div className="kbo-changes">
      {rows.length === 0 ? <div style={{ color: '#71717a' }}>条目没有变化</div> : rows.map((row, index) => (
        <div key={index}>
          <span className={`kbo-tag ${CHANGE_TAGS[row.op][0]}`}>{CHANGE_TAGS[row.op][1]}</span>
          <i className={`kbo-d kbo-c-${row.type || 'object'}`} />
          <span className="kbo-nm">{row.title}</span>
          {row.note ? <span className="kbo-ds">{row.note}</span> : null}
        </div>
      ))}
      {more > 0 ? <div style={{ color: '#71717a' }}>另有 {more} 条</div> : null}
    </div>
  );
}

export function PublishView({ card, clock, now: fixed, act, enabled, openPackage }: ViewProps<PublishState>) {
  const s = card.state;
  const appear = appearAt(clock, s);
  const now = useClock(appear + 400, fixed);
  const [run, error] = useAction(act);
  // before publishing the version does not exist anywhere else: its changes open here, in the card
  const [open, setOpen] = useState(Boolean(s.changes_open));
  const rows = useMemo(() => changeRows(s.changes), [s.changes]);
  const version = s.version ? `v${s.version}` : '';
  const toggle = () => {
    if (!open && !s.changes_open && enabled('view_changes')) run('view_changes');
    setOpen(!open);
  };
  return (
    <div className="kbo-mcard" style={enter(appear, now)}>
      <div className="kbo-pubcard">
        <div className="kbo-qt">{version} 可以发布</div>
        <div className="kbo-pv">
          {COUNT_NAMES.map(([key, name]) => (
            <span key={key}>
              {name} <b>{s.counts?.[key] ?? 0}</b>{s.delta?.[key] ? <em>{signed(s.delta[key] as number)}</em> : null}
            </span>
          ))}
        </div>
        <div className="kbo-act kbo-pubact">
          {s.published ? (
            <>
              <span className="kbo-done-line" style={{ margin: 0 }}><Ok />已发布</span>
              <span className="kbo-btn kbo-sm"
                onClick={() => openPackage({ package_id: s.package_id, version: s.version, tab: 'ov', diff: true })}>查看变更</span>
            </>
          ) : (
            <>
              <span className="kbo-btn kbo-sm" onClick={toggle}>{open ? '收起变更' : '查看变更'}</span>
              <span className={`kbo-btn kbo-sm kbo-pri${enabled('publish') ? '' : ' kbo-dis'}`}
                onClick={() => enabled('publish') && run('publish')}>发布 {version}</span>
            </>
          )}
        </div>
        {open && !s.published ? <ChangeList rows={rows} total={s.changes_total} /> : null}
        <ErrorLine error={error} />
      </div>
    </div>
  );
}

export function PublishedLineView({ card, clock, now: fixed, openPackage }: ViewProps<PublishedLine>) {
  const s = card.state;
  const appear = appearAt(clock, s);
  const now = useClock(appear + 400, fixed);
  return (
    <div className="kbo-done-line kbo-publine" style={enter(appear, now)}>
      <Ok />已发布 v{s.version}{s.default_for_new ? '，新会话默认使用' : ''}
      <a onClick={() => openPackage({ package_id: s.package_id, version: s.version, tab: 'ov' })}>
        打开本体包<Icon name="right" />
      </a>
    </div>
  );
}

// ---- consumer ----------------------------------------------------------------------------------------------

export function OpenPackageView({ card, clock, now: fixed }: ViewProps<OpenPackageState>) {
  const s = card.state;
  const appear = appearAt(clock, s);
  const now = useClock(appear + 1100, fixed);
  const name = typeof s.package === 'string' ? s.package : s.package?.name || '';
  const done = Boolean(s.done) && age(appear, now) >= 1.0;
  return (
    <div className="kbo-sumline" style={enter(appear, now)}>
      <span className="kbo-ok" style={{ width: 14 }}>{done ? <Icon name="check" /> : <Spin />}</span>
      打开本体包<span className="kbo-mu">{name} v{s.version}</span><span className="kbo-sp" />
      <span className="kbo-mu">{done ? `根目录 · ${s.objects ?? 0} 个对象` : '读取中'}</span>
    </div>
  );
}

/** When a state flag was first seen true on this card; -Infinity for a card from history. */
function useFirstSeen(flag: boolean, clock: CardClock): Moment {
  const seen = useRef<Moment>(flag ? (clock.live ? Date.now() : -Infinity) : null);
  if (flag && seen.current == null) seen.current = clock.live ? Date.now() : -Infinity;
  return flag ? seen.current : null;
}

export function DatasourceSetupView(props: ViewProps<DatasourceSetup>) {
  const { card, clock, now: fixed, act, enabled } = props;
  const s = card.state;
  const appear = appearAt(clock, s);
  const logs = s.log || [];
  const shownAt = pace(logs.map((line) => local(clock, line.t, appear)), null, 0.7);
  const confirmedAt = useFirstSeen(Boolean(s.confirmed), clock);
  const readyAt = s.ready ? settleAt(shownAt, 0.3) : null;
  const now = useClock(Math.max(settleAt([...shownAt, appear, confirmedAt]), readyAt ?? 0), fixed);
  const [run, error] = useAction(act);
  useEffect(() => {
    if (s.confirmed && clock.live) window.dispatchEvent(new CustomEvent('kb-onto:context-changed'));
  }, [s.confirmed, clock.live]);
  if (confirmedAt != null && shown(confirmedAt, now, 0.3)) {
    return (
      <div className="kbo-sumline" style={enter(confirmedAt, now, 0.3)}>
        <Ok />接入数据源<span className="kbo-mu">{s.summary}</span><span className="kbo-sp" />
        <span className="kbo-mu" style={{ display: 'flex' }}><Icon name="down" /></span>
      </div>
    );
  }
  const ready = readyAt != null && shown(readyAt, now);
  const tap = (id: string) => {
    if (enabled(id)) run(id);
    if (id === 'manual' || id === 'adjust') props.openPackage({ tab: 'ds' });
  };
  return (
    <div className="kbo-mcard" style={enter(appear, now)}>
      <CardHead>
        <Icon name="db" size={15} />查运行数据前要接数据源<span className="kbo-sp" />
        <em>本题用到 {(s.objects || []).join(' · ')}</em>
      </CardHead>
      <div className="kbo-dopt">
        <div className={`kbo-o${s.mode === 'ai' ? ' kbo-on' : ''}`} onClick={() => !s.mode && tap('auto')}>
          <span className="kbo-ic"><Icon name="sparkle" /></span>
          <div><b>AI 自动配置</b><i>从已接入的连接器里匹配表和字段</i></div>
        </div>
        <div className={`kbo-o${s.mode === 'manual' ? ' kbo-on' : ''}`} onClick={() => tap('manual')}>
          <span className="kbo-ic"><Icon name="sliders" /></span>
          <div><b>手动配置</b><i>在本体包的数据源页逐项设置</i></div>
        </div>
      </div>
      {s.mode === 'ai' ? (
        <div className="kbo-alog">
          {logs.map((line, index) => (shown(shownAt[index], now) ? (
            <div className="kbo-l" key={index} style={enter(shownAt[index], now, 0, 0.25, 4)}>
              <span className={line.status === 'ok' ? 'kbo-ok' : 'kbo-wa'}><Icon name={line.status === 'ok' ? 'check' : 'cross'} /></span>
              {codeSpans(line.text).map((part, i) => (part.code ? <code key={i}>{part.text}</code> : <span key={i}>{part.text}</span>))}
              <span className="kbo-r">{line.result}</span>
            </div>
          ) : null))}
        </div>
      ) : null}
      <div className="kbo-cact">
        <span className={`kbo-btn kbo-sm${ready ? '' : ' kbo-dis'}`} onClick={() => ready && tap('adjust')}>去调整</span>
        <span className={`kbo-btn kbo-sm kbo-pri${ready ? '' : ' kbo-dis'}`}
          onClick={() => ready && enabled('confirm') && run('confirm')}>确认并继续</span>
      </div>
      <ErrorLine error={error} />
    </div>
  );
}

export function StepsView({ card, clock, now: fixed }: ViewProps<StepsState>) {
  const items = card.state.items || [];
  const appear = appearAt(clock, card.state);
  const shownAt = pace(items.map((item) => local(clock, item.t0, appear)), null, 1.1);
  const doneAt = items.map((item, i) => {
    if (item.state !== 'done' && item.state !== 'failed') return null;
    const start = shownAt[i];
    const end = local(clock, item.t1, start);
    return start == null || end == null ? null : Math.max(end, start + 1000);
  });
  const now = useClock(settleAt([...shownAt, ...doneAt]), fixed);
  if (!shown(shownAt[0], now)) return null;
  return (
    <div className="kbo-steps" style={enter(shownAt[0], now)}>
      {items.map((item, i) => {
        if (!shown(shownAt[i], now)) return null;
        const done = shown(doneAt[i], now);
        const failed = done && item.state === 'failed';
        return (
          <div className="kbo-st" key={i} style={enter(shownAt[i], now, 0, 0.25, 4)}>
            <span className={failed ? 'kbo-bad' : done ? 'kbo-ok' : ''} style={{ display: 'flex', width: 14 }}>
              {failed ? <Icon name="cross" /> : done ? <Icon name="check" /> : <Spin />}
            </span>
            <span className="kbo-nm">{item.label}</span>
            <span className="kbo-tgt">{item.target}</span>
            <span className="kbo-r">{done ? item.result : '进行中'}</span>
          </div>
        );
      })}
    </div>
  );
}

function useWidth(fallback: number): [RefObject<HTMLDivElement>, number] {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(fallback);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const measure = () => setWidth(Math.max(320, Math.round(el.clientWidth) || fallback));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [fallback]);
  return [ref, width];
}

export function ReasoningPathView({ card, clock, now: fixed }: ViewProps<ReasoningPath>) {
  const s = card.state;
  const appear = appearAt(clock, s);
  const [ref, width] = useWidth(590);
  const layout = useMemo(() => layoutPath(s, width), [s, width]);
  const nodeAt = pace((s.nodes || []).map((node) => local(clock, node.t, appear)), at(appear, 0.4), 0.5);
  const lastAt = nodeAt.length ? nodeAt[nodeAt.length - 1] : appear;
  const dimAt = at(lastAt, 0.5);
  const now = useClock(settleAt([...nodeAt, dimAt]), fixed);
  const marker = `kbo-pa-${card.card_id}`;
  const visible = nodeAt.filter((moment) => shown(moment, now)).length;
  return (
    <div className="kbo-mcard" style={enter(appear, now)} ref={ref}>
      <CardHead><Icon name="graph" size={15} />推理路径<em>{visible} 个节点</em><span className="kbo-sp" /></CardHead>
      <div className="kbo-pcv" style={{ height: layout.height }}>
        <svg viewBox={`0 0 ${layout.width} ${layout.height}`} style={{ width: layout.width, height: layout.height }}>
          <defs>
            <marker id={marker} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto">
              <path d="M0 0 8 4 0 8z" fill="#2f6fe4" />
            </marker>
          </defs>
          {layout.edges.map((edge, i) => {
            const end = nodeAt[Math.max(edge.from, edge.to)];
            if (!shown(end, now, -0.45)) return null;
            const p = end === -Infinity ? 1 : clamp01(age((end as number) - 450, now) / 0.4);
            return (
              <path key={i} d={edge.d} stroke="#2f6fe4" strokeWidth={1.8} fill="none"
                strokeDasharray={edge.length.toFixed(1)} strokeDashoffset={(edge.length * (1 - p)).toFixed(1)}
                markerEnd={p >= 1 ? `url(#${marker})` : undefined} />
            );
          })}
        </svg>
        {layout.nodes.map((node, i) => (shown(nodeAt[i], now) ? (
          <div key={node.id}>
            <div className="kbo-pn" style={{ left: node.x, top: node.y, ...fade(nodeAt[i], now, 0, 0.3) }}>
              <span className="kbo-no">{node.no}</span><i className="kbo-d" style={{ background: PATH_COLOURS[node.type] }} />{node.label}
            </div>
            {node.value ? (
              <div className="kbo-pa" style={{ left: node.x, top: node.y + 19, ...fade(nodeAt[i], now, 0.15, 0.3) }}>{node.value}</div>
            ) : null}
          </div>
        ) : null))}
        {layout.edges.map((edge, i) => {
          const end = nodeAt[Math.max(edge.from, edge.to)];
          const done = end === -Infinity || (end != null && age((end as number) - 450, now) >= 0.4);
          return done && edge.label ? (
            <div key={`l${i}`} className="kbo-pl" style={{ left: edge.labelX, top: edge.labelY }}>{edge.label}</div>
          ) : null;
        })}
        {shown(dimAt, now) ? layout.dims.map((dim) => (
          <div key={dim.id} className="kbo-pn kbo-dim" style={{ left: dim.x, top: dim.y, ...fade(dimAt, now, 0, 0.4) }}>
            <i className="kbo-d" style={{ background: PATH_COLOURS[dim.type] }} />{dim.label}
          </div>
        )) : null}
      </div>
    </div>
  );
}

export const TYPE_RATE = 32; // characters a second, as in the design

/** Labels of cited evidence that came without one, looked up once each. */
function useEvidenceLabels(ids: string[], resolve?: (id: string) => Promise<string>): Record<string, string> {
  const [labels, setLabels] = useState<Record<string, string>>({});
  const key = ids.join(',');
  useEffect(() => {
    if (!resolve || !key) return undefined;
    let live = true;
    for (const id of key.split(',')) {
      resolve(id).then((label) => live && label && setLabels((cur) => ({ ...cur, [id]: label }))).catch(() => undefined);
    }
    return () => {
      live = false;
    };
  }, [key, resolve]);
  return labels;
}

function AnswerTable({ table }: { table: Extract<Segment, { kind: 'table' }> }) {
  return (
    <table className="kbo-atable">
      <thead><tr>{table.head.map((cell, i) => <th key={i}>{cell}</th>)}</tr></thead>
      <tbody>{table.rows.map((row, r) => <tr key={r}>{row.map((cell, i) => <td key={i}>{cell}</td>)}</tr>)}</tbody>
    </table>
  );
}

export function AnswerView({ card, clock, now: fixed, openEvidence, openEvidenceId, evidenceLabel }: ViewProps<AnswerState>) {
  const s = card.state;
  const pieces = useMemo(() => prepareAnswer(s.blocks || []), [s.blocks]);
  // a marker's evidence has no label of its own: another label of the card, or the evidence itself, names it
  const named = useMemo(() => {
    const out: Record<string, string> = {};
    for (const cite of pieces.flatMap((piece) => piece.cites)) if (cite.evidence_id && cite.label) out[cite.evidence_id] ??= cite.label;
    return out;
  }, [pieces]);
  const unnamed = useMemo(() => [...new Set(pieces.flatMap((piece) => piece.cites)
    .filter((cite) => cite.evidence_id && !cite.label && !named[cite.evidence_id]).map((cite) => cite.evidence_id as string))], [pieces, named]);
  const looked = useEvidenceLabels(unnamed, evidenceLabel);
  const appear = appearAt(clock, s);
  const total = pieces.reduce((sum, piece) => sum + piece.length, 0);
  const now = useClock(s.streaming ? Infinity : appear + (total / TYPE_RATE) * 1000 + 300, fixed);
  const count = appear === -Infinity ? total : Math.floor(Math.max(0, age(appear, now)) * TYPE_RATE);
  const parts = revealAnswer(pieces, count);
  const typing = parts.length > 0 && (!parts[parts.length - 1].full || parts.length < pieces.length);
  const cursorAtEnd = Boolean(s.streaming) && !typing && parts.length > 0;
  if (!shown(appear, now)) return null;
  const nodes: ReactNode[] = [];
  let list: ReactNode[] = [];
  parts.forEach((part, index) => {
    const { piece } = part;
    if (list.length && piece.kind !== 'li') {
      nodes.push(<ul key={`u${index}`}>{list}</ul>);
      list = [];
    }
    if (piece.kind === 'hr') {
      nodes.push(<hr key={index} className="kbo-ahr" />);
      return;
    }
    const cursor = !part.full || (index === parts.length - 1 && cursorAtEnd);
    const labelled = part.full && piece.cites.length > 0;
    const tail = (
      <>
        {labelled ? ' ' : null}
        {labelled ? piece.cites.map((cite, i) => {
          const id = cite.evidence_id;
          const label = cite.label || (id && (named[id] || looked[id])) || '原文';
          return <CiteChip key={i} cite={{ ...cite, label }} hot={Boolean(id) && id === openEvidenceId} onOpen={openEvidence} />;
        }) : null}
        {cursor ? <span className="kbo-ans-cursor" /> : null}
      </>
    );
    const words = (value: string) => (piece.kind === 'b' ? <b>{value}</b> : value);
    const hasTable = part.segments.some((segment) => segment.kind === 'table');
    // text and tables of one block: the labels and the cursor go after whatever comes last
    const lastSegment = part.segments[part.segments.length - 1];
    const content = hasTable ? (
      <>
        {part.segments.map((segment, i) => (segment.kind === 'table' ? <AnswerTable key={i} table={segment} /> : (
          <p key={i}>{words(segment.text)}{segment === lastSegment ? tail : null}</p>
        )))}
        {lastSegment.kind === 'table' && (labelled || cursor) ? <p>{tail}</p> : null}
      </>
    ) : <>{words(part.segments.map((segment) => (segment.kind === 'text' ? segment.text : '')).join(''))}{tail}</>;
    if (piece.kind === 'li') list.push(<li key={index}>{content}</li>);
    else if (piece.kind === 'quote') nodes.push(<blockquote key={index} className="kbo-aquote">{content}</blockquote>);
    else nodes.push(hasTable ? <div key={index}>{content}</div> : <p key={index}>{content}</p>);
  });
  if (list.length) nodes.push(<ul key="u-end">{list}</ul>);
  return <div className="kbo-bd">{nodes}</div>;
}

const EVIDENCE_TAGS: Record<EvidenceNode['kind'], [string, string]> = {
  calc: ['k', '计算'], query: ['q', '查询'], rule: ['r', '规则'], source: ['s', '原文'],
};

/** 「11-29 24:00」 from the ISO time the data reaches (midnight reads as the end of the day before). */
export function asOfLabel(value: string | undefined): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(value || '');
  if (!match) return value || '';
  const [, y, m, d, hh, mm] = match;
  if (hh === '00' && mm === '00') {
    const before = new Date(Date.UTC(Number(y), Number(m) - 1, Number(d)) - 86_400_000);
    const month = String(before.getUTCMonth() + 1).padStart(2, '0');
    const day = String(before.getUTCDate()).padStart(2, '0');
    return `${month}-${day} 24:00`;
  }
  return `${m}-${d} ${hh}:${mm}`;
}

export function EvidenceChainView({ card, clock, now: fixed, openEvidence, openEvidenceId }: ViewProps<EvidenceChain>) {
  const s = card.state;
  const appear = appearAt(clock, s);
  const rows = s.rows || [];
  const now = useClock(appear + (0.3 + rows.length * 1.0 + 0.5) * 1000, fixed);
  const node = (moment: Moment, cls: string, tag: string, item: { evidence_id?: string; title: string; sub?: string }, key: string) => {
    const id = item.evidence_id;
    return (
      <div key={key} className={`kbo-evn kbo-${cls}${id && id === openEvidenceId ? ' kbo-hot' : ''}${id ? ' kbo-click' : ''}`}
        style={enter(moment, now, 0, 0.3, 4)} data-evidence={id} onClick={id ? () => openEvidence(id) : undefined}>
        <span className="kbo-etg">{tag}</span><b>{stripMarkers(item.title)}</b><i>{stripMarkers(item.sub)}</i>
      </div>
    );
  };
  const arrow = (moment: Moment, key: string) => (
    <span key={key} className="kbo-eva" style={fade(moment, now, 0, 0.3)}><Icon name="left" /></span>
  );
  const evidence = (moment: Moment, items: EvidenceNode[], key: string) => {
    const nodes = items.map((item, j) => node(at(moment, 0.1 * j), EVIDENCE_TAGS[item.kind]?.[0] || 'q',
      EVIDENCE_TAGS[item.kind]?.[1] || '依据', item, `${key}${j}`));
    return nodes.length === 1 && key === 'm' ? nodes[0] : <div className="kbo-evc" key={key}>{nodes}</div>;
  };
  return (
    <div className="kbo-mcard kbo-evcard" style={enter(appear, now)}>
      <CardHead>
        <Icon name="lineage" size={15} />证据链<span className="kbo-sp" />
        <em>{[s.package_version && `本体包 v${s.package_version}`, s.data_as_of && `数据截至 ${asOfLabel(s.data_as_of)}`]
          .filter(Boolean).join(' · ')}</em>
      </CardHead>
      {rows.map((row, r) => {
        const base = at(appear, 0.3 + r * 1.0);
        return (
          <div className="kbo-evr" key={r}>
            {node(base, 'c', '结论', row.conclusion, 'c')}
            {arrow(at(base, 0.3), 'a1')}
            {evidence(at(base, 0.3), row.middle || [], 'm')}
            {arrow(at(base, 0.6), 'a2')}
            {evidence(at(base, 0.6), row.leaves || [], 'l')}
          </div>
        );
      })}
    </div>
  );
}

export function UnknownCardView() {
  return <div className="kbo-sumline kbo-unknown">此卡片需要更新插件</div>;
}

export function CardErrorView({ message }: { message: string }) {
  return (
    <div className="kbo-sumline">
      <span className="kbo-wa"><Icon name="cross" /></span>卡片没能加载<span className="kbo-sp" />
      <span className="kbo-mu">{message}</span>
    </div>
  );
}

export const VIEWS: Record<string, (props: ViewProps<never>) => ReactNode> = {
  material_analysis: MaterialAnalysisView as (props: ViewProps<never>) => ReactNode,
  question: QuestionView as (props: ViewProps<never>) => ReactNode,
  check: CheckView as (props: ViewProps<never>) => ReactNode,
  publish: PublishView as (props: ViewProps<never>) => ReactNode,
  published_line: PublishedLineView as (props: ViewProps<never>) => ReactNode,
  open_package: OpenPackageView as (props: ViewProps<never>) => ReactNode,
  datasource_setup: DatasourceSetupView as (props: ViewProps<never>) => ReactNode,
  steps: StepsView as (props: ViewProps<never>) => ReactNode,
  reasoning_path: ReasoningPathView as (props: ViewProps<never>) => ReactNode,
  answer: AnswerView as (props: ViewProps<never>) => ReactNode,
  evidence_chain: EvidenceChainView as (props: ViewProps<never>) => ReactNode,
};

