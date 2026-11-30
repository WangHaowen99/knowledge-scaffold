// 概览 (ontology-package/v1 §4): numbers, health, to-dos, usage, evaluation, changes, sources.

import { Fragment, useEffect, useState } from 'react';
import type { DiffChange, Failure, Overview, RsiStatus, SourceItem, Todo } from '../api/types.ts';
import { firstChar, mmdd, TYPE_CLS, TYPE_LABEL } from '../logic/format.ts';
import { parseTab } from '../logic/route.ts';
import { A, Ava, Kt, Spin, Tap, TBtn, toast } from '../ui/common.tsx';
import { Icon } from '../ui/Icon.tsx';
import { useApi, useLoad } from '../ui/load.ts';
import type { PkgCtx } from './PackagePage.tsx';

function diffRequested(): boolean {
  const query = window.location.hash.split('?')[1] ?? '';
  return new URLSearchParams(query).get('diff') === '1';
}

export function OverviewTab({ ctx }: { ctx: PkgCtx }) {
  const api = useApi();
  const ov = useLoad(`p:${ctx.pid}:${ctx.ver}:ov`, () => api.overview(ctx.pid, ctx.ver));
  const evals = useLoad(`p:${ctx.pid}:${ctx.ver}:evals`, () => api.evaluations(ctx.pid, ctx.ver));
  // deep link from the publish card's 「查看变更」: #/packages/<pid>?ver=<v>&diff=1 opens the comparison
  const [drawer, setDrawer] = useState<'failures' | 'diff' | null>(() => (diffRequested() ? 'diff' : null));
  const o = ov.data;
  if (ov.error) return <div className="errline"><Icon name="x" />{ov.error.message}</div>;
  if (!o) return null;
  const evaluationId = evals.data?.[0]?.id ?? o.eval?.id ?? null;
  return (
    <>
      <Band o={o} />
      <div className="ogrid">
        <Todos todos={o.todos} go={(tab) => ctx.move({ tab: parseTab(tab === 'lineage' ? 'l' : tab === 'datasource' ? 'ds' : tab) })} />
        <Usage o={o} ver={ctx.ver} />
        <EvalCard o={o} ctx={ctx} evaluationId={evaluationId} onFailures={() => setDrawer('failures')} />
      </div>
      <div className="ogrid2">
        <DiffCard diff={o.diff} onAll={() => setDrawer('diff')} />
        <Sources sources={o.sources} onLineage={() => ctx.move({ tab: 'l' })} />
      </div>
      {drawer === 'failures' && evaluationId && <FailuresDrawer evaluationId={evaluationId} onClose={() => setDrawer(null)} />}
      {drawer === 'diff' && <DiffDrawer ctx={ctx} against={o.diff?.against ?? undefined} onClose={() => setDrawer(null)} />}
    </>
  );
}

function Band({ o }: { o: Overview }) {
  const c = o.counts;
  const kp = (n: number | undefined, label: string, cls?: string) => (
    <div className="kp"><b className="num">{n ?? 0}</b><span>{cls && <i className={`dt c-${cls}`} />}{label}</span></div>
  );
  const h = o.health;
  const pct = (a: number, b: number) => (b > 0 ? Math.round((a / b) * 100) : 0);
  const row = (k: string, p: number, v: string, color: string) => (
    <div className="r"><span className="k">{k}</span><span className="b"><i style={{ width: `${p}%`, background: color }} /></span><span className="v">{v}</span></div>
  );
  return (
    <div className="oband">
      {kp(c.objects, '对象', 'obj')}{kp(c.relations, '关系')}{kp(c.operations, '操作', 'op')}{kp(c.rules, '规则', 'rule')}{kp(c.metrics, '指标', 'met')}{kp(c.scripts, '脚本')}
      <span className="div" />
      <div className="hm" data-k="health">
        {row('出处', h.provenance ? pct(h.provenance.with, h.provenance.total) : 0, h.provenance ? `${h.provenance.with} / ${h.provenance.total}` : '—', '#16a34a')}
        {row('映射', h.mapping ? pct(h.mapping.mapped, h.mapping.total) : 0, h.mapping ? `${h.mapping.mapped} / ${h.mapping.total}` : '—', '#2563eb')}
        {row('评测', h.eval ? Math.max(0, Math.min(100, h.eval.score)) : 0, h.eval ? `${h.eval.score} 分` : '未评测', '#8b5cf6')}
      </div>
    </div>
  );
}

const TODO_TEXT: Record<string, (n: number) => string> = {
  no_provenance: (n) => `${n} 条没有出处`,
  unmapped_objects: (n) => `${n} 个对象还没接数据`,
  pending_mappings: (n) => `${n} 处映射待确认`,
};
const GOTO_LABEL: Record<string, string> = { lineage: '血缘', datasource: '数据源', graph: '图谱', files: '文件', settings: '设置' };

function Todos({ todos, go }: { todos: Todo[]; go: (tab: string) => void }) {
  return (
    <div className="ocard" data-k="todo-card">
      <div className="oh">待处理{todos.length > 0 && <span className="pill wait">{todos.length}</span>}</div>
      <div style={{ marginTop: 6 }}>
        {todos.length === 0 && <div className="todo" style={{ color: '#71717a' }}>没有待处理的事</div>}
        {todos.map((t) => (
          <div className="todo" key={t.kind}>
            <i className="dt" style={{ background: t.kind === 'pending_mappings' ? '#2563eb' : '#d97706' }} />
            {(TODO_TEXT[t.kind] ?? ((n: number) => `${t.kind} ${n}`))(t.count)}
            <A k={`todo:${t.goto}`} onClick={() => go(t.goto)}>{GOTO_LABEL[t.goto] ?? t.goto}<Icon name="right" /></A>
          </div>
        ))}
      </div>
    </div>
  );
}

function Usage({ o, ver }: { o: Overview; ver: string }) {
  const q = o.usage.questions_7d;
  const max = Math.max(10, ...q);
  const points = q.map((v, i) => `${i * 22},${34 - (v / max) * 34}`).join(' ');
  return (
    <div className="ocard" data-k="use-card">
      <div className="oh">使用</div>
      <div className="big">{o.usage.locked_sessions}<small>个会话锁定 v{ver}</small></div>
      <div className="orow">近 7 天 {o.usage.questions_7d_total} 次提问<span style={{ flex: 1 }} /><svg width="140" height="36"><polyline points={points} fill="none" stroke="#2563eb" strokeWidth="1.6" /></svg></div>
      <div className="orow">
        {o.usage.agents.map((a, i) => (
          <Fragment key={a.id}>{i > 0 && <span style={{ width: 10 }} />}<Ava agent={a.id} size={20} />{a.name}</Fragment>
        ))}
      </div>
    </div>
  );
}

function EvalCard({ o, ctx, evaluationId, onFailures }: { o: Overview; ctx: PkgCtx; evaluationId: string | null; onFailures: () => void }) {
  const api = useApi();
  const [busy, setBusy] = useState(false);
  const [rsiTick, setRsiTick] = useState(0);
  const e = o.eval;
  const optimize = async () => {
    if (!evaluationId) {
      toast('还没有评测记录，先评测再优化');
      return;
    }
    if (busy) return;
    setBusy(true);
    try {
      const prep = await api.optimize(ctx.pid, ctx.ver, evaluationId);
      const toModeling = prep.routed?.modeling ?? 0;
      if (!prep.rsi) {
        toast(toModeling > 0 ? `${toModeling} 题已交建模，没有要交给 RSI 的题` : '没有要优化的失败题');
        return;
      }
      await api.rsiStart({ ...prep.rsi, optimization_id: prep.rsi.optimization_id ?? prep.id });
      toast(`已创建 RSI 任务：${prep.rsi.name}${toModeling > 0 ? `，${toModeling} 题已交建模` : ''}`);
      setRsiTick((t) => t + 1);
    } catch (err) {
      toast((err as Error).message, true);
    } finally {
      setBusy(false);
    }
  };
  if (!e) {
    return (
      <div className="ocard" data-k="eval-card">
        <div className="oh">评测与优化</div>
        <div className="big">—<small>还没有评测</small></div>
        <div className="orow">在「设置」里导入评测题集，发布前自动评测</div>
        <div className="acts">
          <Tap className="btn sm" onClick={() => ctx.move({ tab: 'set' })}>去设置</Tap>
          <Tap className="btn sm pri dis" k="ov-rsi" title="先评测" onClick={optimize}><Icon name="sparkle" style={{ width: 13, height: 13 }} />用 RSI 优化</Tap>
        </div>
      </div>
    );
  }
  const diff = e.previous != null ? e.score - e.previous : null;
  return (
    <div className="ocard" data-k="eval-card">
      <div className="oh">评测与优化</div>
      <div className="big">{e.score}<small>分 · {e.cases} 题{e.at ? ` · ${mmdd(e.at)}` : ''}</small></div>
      <div className="orow">
        {e.previous != null ? <>上一版 {e.previous} 分{diff !== null && diff !== 0 && <span className="up" style={diff < 0 ? { color: '#c9373c' } : undefined}>{diff > 0 ? '↑' : '↓'} {Math.abs(diff)}</span>}</> : '第一次评测'}
        <span style={{ flex: 1 }} />失败 {e.failed ?? 0} 题
      </div>
      <div className="acts">
        <Tap className={`btn sm${evaluationId ? '' : ' dis'}`} onClick={() => (evaluationId ? onFailures() : toast('还没有评测记录'))}>看失败题</Tap>
        <Tap className={`btn sm pri${evaluationId ? '' : ' dis'}`} k="ov-rsi" title={evaluationId ? undefined : '先评测'} onClick={optimize}>
          {busy ? <Spin /> : <Icon name="sparkle" style={{ width: 13, height: 13 }} />}用 RSI 优化
        </Tap>
      </div>
      <RsiLine ctx={ctx} tick={rsiTick} />
    </div>
  );
}

// The latest RSI task of this version (recorded on onto-hub by the plugin), its progress from Swarm, and
// adopting its result as the package's answer guide (ontology-package/v1 §8, §9).
const RSI_RUNNING = new Set(['created', 'queued', 'running']);
const RSI_POLL_MS = 15000;

function RsiLine({ ctx, tick }: { ctx: PkgCtx; tick: number }) {
  const api = useApi();
  const records = useLoad(`p:${ctx.pid}:${ctx.ver}:opt:${tick}`, () => api.optimizations(ctx.pid, ctx.ver));
  const latest = records.data?.find((r) => r.rsi?.task_id) ?? null;
  const taskId = latest?.rsi?.task_id ?? null;
  const [status, setStatus] = useState<RsiStatus | null>(null);
  const [adopted, setAdopted] = useState(false);
  const [working, setWorking] = useState(false);
  useEffect(() => {
    if (!taskId) return undefined;
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const found = await api.rsiStatus(taskId);
        if (!live) return;
        setStatus(found);
        if (RSI_RUNNING.has(found.state)) timer = setTimeout(poll, RSI_POLL_MS);
      } catch {
        if (live) setStatus(null);
      }
    };
    void poll();
    return () => {
      live = false;
      if (timer) clearTimeout(timer);
    };
  }, [api, taskId]);
  if (!taskId || !status) return null;
  const done = status.state === 'completed';
  const adopt = async () => {
    if (working) return;
    setWorking(true);
    try {
      await api.rsiAdopt(taskId, ctx.pid);
      setAdopted(true);
      toast('已采纳为本体包的回答指引，新提问生效');
    } catch (err) {
      toast((err as Error).message, true);
    } finally {
      setWorking(false);
    }
  };
  let text: string;
  if (RSI_RUNNING.has(status.state)) {
    text = status.iteration ? `RSI 优化中 · 第 ${status.iteration}${status.max_iterations ? ` / ${status.max_iterations}` : ''} 轮` : 'RSI 优化排队中';
  } else if (done) {
    text = `RSI 完成${status.best_score != null ? ` · ${Math.round(status.best_score * 100)} 分` : ''}${status.baseline != null ? `（原 ${Math.round(status.baseline * 100)}）` : ''}`;
  } else {
    text = `RSI ${status.state === 'failed' ? '失败' : '已停止'}${status.failure_reason ? ` · ${status.failure_reason}` : ''}`;
  }
  const isAdopted = adopted || Boolean(latest?.rsi?.adopted);
  return (
    <div className="orow" style={{ marginTop: 10 }}>
      {RSI_RUNNING.has(status.state) && <Spin />}{text}
      <span style={{ flex: 1 }} />
      {done && (isAdopted ? <span style={{ color: '#16a34a' }}>已采纳</span>
        : <Tap className="btn sm" onClick={adopt}>{working ? <Spin /> : null}采纳</Tap>)}
    </div>
  );
}

function ChangeRow({ c }: { c: DiffChange }) {
  const tag = c.op === 'add' ? ['add', '新增'] : c.op === 'remove' ? ['mod', '删除'] : ['mod', '修改'];
  return (
    <div className="chg">
      <span className={`tag ${tag[0]}`}>{tag[1]}</span>
      <i className={`dt c-${TYPE_CLS[c.type] || 'ent'}`} />
      <span className="nm">{c.title}</span>
      <span className="ds">{c.op === 'modify' && c.summary ? c.summary : TYPE_LABEL[c.type]}</span>
    </div>
  );
}

function DiffCard({ diff, onAll }: { diff: Overview['diff']; onAll: () => void }) {
  return (
    <div className="ocard" data-k="diff-card">
      <div className="oh">{diff?.against ? `相对 v${diff.against}` : '变更'}<span className="sp" />{diff && diff.total > 0 && <TBtn icon="lineage" onClick={onAll}>逐项对比</TBtn>}</div>
      <div style={{ marginTop: 6 }}>
        {!diff && <div className="chg" style={{ color: '#71717a' }}>第一个版本</div>}
        {diff && diff.changes.length === 0 && <div className="chg" style={{ color: '#71717a' }}>条目没有变化</div>}
        {diff?.changes.slice(0, 5).map((c) => <ChangeRow key={`${c.op}${c.type}${c.key}`} c={c} />)}
      </div>
    </div>
  );
}

function Sources({ sources, onLineage }: { sources: SourceItem[]; onLineage: () => void }) {
  return (
    <div className="ocard" data-k="src-card">
      <div className="oh">来源<span className="sp" /><A k="todo:l" onClick={onLineage}>看血缘</A></div>
      <div style={{ marginTop: 6 }}>
        {sources.map((s, i) => (
          <div className="rf" key={`${s.kind}${i}`}>
            {s.kind === 'kb' ? <Kt cls="a" ch={firstChar(s.name)} /> : <span className="ic"><Icon name={s.kind === 'upload' ? 'paper' : 'db'} /></span>}
            <div className="tx">
              <b>{s.name}</b>
              <i>{s.kind === 'kb' ? `${s.documents ?? 0} 份文档` : s.kind === 'upload' ? `${s.documents ?? 0} 份` : `连接器 · ${s.tables ?? 0} 张表`}</i>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

const CATEGORY: Record<string, string> = { knowledge: '知识', usage: '用法', data: '数据' };

function FailuresDrawer({ evaluationId, onClose }: { evaluationId: string; onClose: () => void }) {
  const api = useApi();
  const f = useLoad(`ev:${evaluationId}:failures`, () => api.failures(evaluationId));
  return (
    <div className="drawer wide" role="dialog" aria-label="失败题">
      <div className="drh"><b>失败题</b><span className="sp" /><Tap className="ib" onClick={onClose}><Icon name="x" /></Tap></div>
      <div className="dm">{f.data ? `${f.data.length} 题` : ''}</div>
      <div className="dlist">
        {(f.data ?? []).map((x: Failure) => (
          <div className="fq" key={x.case_id}>
            <b>{x.question}</b>{x.category && <span className="tg2">{CATEGORY[x.category] ?? x.category}</span>}
            {x.expected && <div className="m">应为：{x.expected}</div>}
            {x.actual && <div className="m">实际：{x.actual}</div>}
            {x.reason && <div className="m">原因：{x.reason}</div>}
          </div>
        ))}
      </div>
    </div>
  );
}

function DiffDrawer({ ctx, against, onClose }: { ctx: PkgCtx; against?: string; onClose: () => void }) {
  const api = useApi();
  const d = useLoad(`p:${ctx.pid}:${ctx.ver}:diff:${against ?? ''}`, () => api.diff(ctx.pid, ctx.ver, against));
  return (
    <div className="drawer wide" role="dialog" aria-label="逐项对比">
      <div className="drh"><b>{d.data ? `v${ctx.ver} 相对 v${d.data.against}` : '逐项对比'}</b><span className="sp" /><Tap className="ib" onClick={onClose}><Icon name="x" /></Tap></div>
      <div className="dm">{d.data ? `${d.data.total} 处变更` : ''}</div>
      <div className="dlist">{(d.data?.changes ?? []).map((c) => <ChangeRow key={`${c.op}${c.type}${c.key}`} c={c} />)}</div>
    </div>
  );
}
