// 待处理与复核（设计稿 inbox）：左栏列表与筛选，中间按类型的详情，右栏影响范围、今天的进度。
// 接口：IN-01～IN-04；高置信合并项里单独改判走 AB-11 / AB-12；「运行结果」读 AB-16、回退走 AB-17。
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useApp, useProject } from '../../app/context.js';
import { isNodeUnit, multiSlice, sliceName, unitTitle } from '../../state/flow.js';
import { hrefFor, navigate, pagePath } from '../../app/router.js';
import { toast } from '../../app/toast.jsx';
import { errorText } from '../../api/errors.js';
import { ShellP } from '../../shell/Shell.jsx';
import {
  Button, Card, Chip, Empty, Ev, Icon, KV, Kbd, Menu, Modal, Note, Prog, cx, useOutside,
} from '../../ui/index.jsx';
import { Conf } from '../workbench/autobuild.jsx';
import { CustomAnswer } from '../../components/CustomAnswer.jsx';
import { savedText } from '../workbench/roundState.js';
import { inlineTokens } from '../workbench/md.js';
import * as M from './inboxModel.js';
import '../../styles/inbox.css';

const AMBER_CARD = { borderColor: 'var(--a100)', background: 'linear-gradient(180deg,#FFFBF2,#fff)' };
const DONE_TOAST = {
  accept: ['已接受', 'check'],
  rejudge: ['已改判，助手正在重做', 'edit'],
  use_generic: ['已按通用要求处理', 'check'],
  refresh: ['已开始刷新', 'refresh'],
  keep_stale: ['先不管，保持过期', 'check'],
  resume: ['已续跑，进展在对话里', 'play'],
  abandon: ['已放弃', 'undo'],
  execute: ['清单已确认，开始按清单修改', 'check'],
  dismiss: ['已忽略', 'check'],
};

// 正文里的 [^n] 渲染成出处角标，[[名称]] 只保留文字
function BgText({ text, anchors }) {
  const map = Object.fromEntries((anchors || []).map((a) => [a.n, a]));
  return inlineTokens(text).map((t, i) => {
    if (t.t === 'cite') {
      const a = map[t.v];
      return a ? <Ev key={i} anchor={a.anchor} label={a.label || M.anchorLabel(a.anchor)} /> : null;
    }
    return <Fragment key={i}>{t.v}</Fragment>;
  });
}

function Opts({ options, sel, onPick, tagOf, text, setText, multi = false, allowCustom, inputRef, title, busy, placeholder, maxLength }) {
  return (
    <div className="col" style={{ gap: 8, marginTop: 14 }}>
      {options.map((o, i) => (
        <label key={o.id} className={cx('opt', M.isPicked(sel, i) && 'on')}>
          <input type={multi ? 'checkbox' : 'radio'} name="inbox-answer" checked={M.isPicked(sel, i)} disabled={busy} onChange={() => onPick(i)} />
          <span className="k">{i + 1}</span>
          <div className="grow">
            <div className="t row g4"><span>{o.label}</span>{tagOf?.(o, i)}</div>
            {o.consequence ? <div className="c">{o.consequence}</div> : null}
          </div>
        </label>
      ))}
      {allowCustom && <CustomAnswer data-ib-edit="1" title={title} hasOptions={options.length > 0} multi={multi}
        value={text} onChange={setText} inputRef={inputRef} disabled={busy} placeholder={placeholder} maxLength={maxLength} />}
    </div>
  );
}

// ---------- 各类事项的详情 ----------
function DecisionBody({ q, ...p }) {
  return (
    <>
      {q.background_md ? <div className="sm muted mt12"><BgText text={q.background_md} anchors={q.anchors} /></div> : null}
      <Opts options={q.options || []} {...p} multi={!!q.multi} maxLength={q.custom_max_length}
        placeholder={q.custom_placeholder}
        tagOf={(o) => (o.recommended ? <Chip tone="blue" sm>推荐</Chip> : null)} />
    </>
  );
}

function ChangeListBody({ d, act, batch, busy }) {
  const points = d.points || [];
  const [checked, setChecked] = useState(() => new Set(points.filter((x) => x.confidence === 'high' && x.state === 'pending').map((x) => x.id)));
  const [editing, setEditing] = useState(null);
  const [draft, setDraft] = useState('');
  const sel = points.filter((x) => x.state === 'pending' && x.confidence === 'high' && checked.has(x.id)).map((x) => x.id);
  const toggle = (id) => setChecked((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const save = async (pt) => {
    if (!draft.trim()) return;
    if (await act('rewrite_point', { point_id: pt.id, text: draft.trim() }, { silent: true })) {
      setEditing(null);
      toast('已保存改写', 'edit');
    }
  };
  const low = points.filter((x) => x.confidence === 'low' && x.state === 'pending');
  return (
    <>
      <div className="row mt12">
        <span className="sp" />
        <Button size="sm" kind="primary" disabled={!sel.length || busy} onClick={() => batch({ action: 'accept_change_points', change_list_id: d.id, point_ids: sel })}>接受选中的 {sel.length} 项</Button>
      </div>
      <div className="tbl-wrap mt12">
        <table className="tbl g2-ct">
          <thead><tr><th style={{ width: 34 }} /><th>变更点（条件 / 取值 / 范围）</th><th>出处</th><th>把握</th><th>影响</th><th style={{ width: 120 }} /></tr></thead>
          <tbody>
            {points.map((pt) => {
              const [cl, tone] = M.CONFIDENCE_LABEL[pt.confidence] || ['—', 'gray'];
              const isEdit = editing === pt.id;
              const done = pt.state !== 'pending';
              return (
                <tr key={pt.id} className={cx(pt.confidence === 'low' && 'low', isEdit && 'edit')}>
                  <td>
                    {done ? <span style={{ color: 'var(--blue)' }}><Icon name="check" size={14} /></span>
                      : pt.confidence === 'low' ? <span title="把握低，只能单独确认"><Icon name="lock" size={14} /></span>
                        : (
                          <span
                            className={cx('chk', checked.has(pt.id) && pt.confidence === 'high' && 'on')}
                            title={pt.confidence === 'high' ? '' : '把握中等，要单独确认'}
                            style={pt.confidence === 'high' ? undefined : { cursor: 'not-allowed' }}
                            onClick={() => pt.confidence === 'high' && toggle(pt.id)}
                          />
                        )}
                  </td>
                  <td>
                    {isEdit ? (
                      <div className="inp focus" style={{ height: 30 }}>
                        <input autoFocus value={draft} onChange={(e) => setDraft(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') save(pt); if (e.key === 'Escape') setEditing(null); }} />
                      </div>
                    ) : (
                      <><b style={{ fontWeight: 600 }}>{pt.n}.</b> {M.changePointText(pt)}{done ? <> <Chip tone="gray" sm>{pt.state === 'rewritten' ? '已改写' : '已接受'}</Chip></> : null}</>
                    )}
                  </td>
                  <td><Ev anchor={pt.anchor} label={pt.anchor_label} /></td>
                  <td><Chip tone={tone} sm>{cl}</Chip></td>
                  <td className="muted">{(pt.impact || []).map(M.impactName).join('、')}</td>
                  <td>
                    {isEdit ? <Button size="xs" kind="soft" disabled={!draft.trim() || busy} onClick={() => save(pt)}>保存改写</Button> : (
                      <span className="row g4">
                        {!done ? <Button size="xs" disabled={busy} onClick={() => act('accept_points', { point_ids: [pt.id] }, { silent: true }).then((ok) => ok && toast(`已接受第 ${pt.n} 条`, 'check'))}>接受</Button> : null}
                        <Button size="xs" kind="ghost" onClick={() => { setEditing(pt.id); setDraft(M.changePointText(pt)); }}>改写</Button>
                      </span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {low.map((pt) => (
        <div className="mt12" key={pt.id}><Note tone="amber">第 {pt.n} 条把握低：{pt.confidence_note || '资料说法不完整'}</Note></div>
      ))}
    </>
  );
}

function ReviewBody({ d, item, act, sub, busy, ...p }) {
  const { pid } = useProject();
  const adopted = M.adoptedIndex(d.options, d.chosen);
  const changed = p.text != null ? !!p.text.trim() : p.sel != null && p.sel !== adopted;
  const rejudge = () => {
    if (!changed) { toast(p.allowCustom ? '请选择其他选项或填写新的回答' : '请选择其他选项', 'info'); return; }
    const plan = M.confirmPlan({ kind: 'review', actions: ['rejudge'] }, d, p.sel, p.text);
    if (plan.error) toast(plan.error, 'alert');
    else act(plan.action, plan.body);
  };
  return (
    <>
      <div className="card pad mt16" style={{ background: 'linear-gradient(180deg,#F7F7FF,#fff)', borderColor: 'var(--i100)' }}>
        <div className="row">
          <Chip tone="indigo" icon="bot">运行 #{item.run?.run_no} · {M.hhmm(d.at)} 自动决定</Chip><span className="sp" />
          置信度 <Conf v={d.confidence} threshold={d.threshold} /><span className="xs muted">阈值 {(d.threshold ?? 0.8).toFixed(2)}</span>
        </div>
        <div className="sm mt8">{d.reason_text}依据：{(d.anchors || []).map((a) => <Ev key={a.n} anchor={a.anchor} label={a.label || M.anchorLabel(a.anchor)} />)}</div>
      </div>
      <Opts options={d.options || []} {...p} busy={busy} tagOf={(o, i) => (i === adopted ? <Chip tone="indigo" sm>自主构建采用</Chip> : null)} />
      <div className="row mt16 wrap" style={{ gap: 8 }}>
        <Button size="sm" kind="primary" icon="check" disabled={busy} onClick={() => act('accept')}>接受这个决定</Button>
        <Button size="sm" icon="edit" disabled={busy} onClick={rejudge}>{p.text?.trim() ? '按填写的回答改判' : '改判为选中的选项'}</Button>
        <span className="sp" />
        <Button size="sm" kind="ghost" icon="eye" onClick={() => navigate(pagePath('versions', pid), { v: d.slice_version_label || '', run: d.run_id, slice: d.slice?.id })}>{sliceName(d.slice?.id, d.slice?.name) ? '查看这一段的改动' : '查看改动'}</Button>
        {!sub && item.actions?.includes('revert_slice') ? (
          <Button size="sm" kind="ghost" icon="undo" disabled={busy} onClick={() => act('revert_slice')}>回退{sliceName(d.slice?.id, d.slice?.name) ? `「${d.slice.name}」` : ''}到运行前{d.base_version_label ? ` · ${d.base_version_label}` : ''}</Button>
        ) : null}
      </div>
    </>
  );
}

function HighBody({ d, act, openSub, busy }) {
  const n = d.entries?.length || 0;
  return (
    <>
      <div className="row mt12"><span className="sp" /><Button size="sm" kind="primary" icon="check" disabled={busy || !n} onClick={() => act('accept')}>全部接受（{n}）</Button></div>
      <div className="tbl-wrap mt8">
        <table className="tbl compact">
          <thead><tr><th>时间</th><th>自动决定</th><th>置信度</th><th /></tr></thead>
          <tbody>
            {(d.entries || []).map((l) => (
              <tr key={l.id}>
                <td className="muted num">{M.hhmm(l.at)}</td>
                <td>{l.summary || l.chosen}</td>
                <td><Conf v={l.confidence} threshold={l.threshold} /></td>
                <td><Button size="xs" kind="ghost" onClick={() => openSub(l)}>改判</Button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function SuspensionBody({ d, item, act, busy, ...p }) {
  const { pid } = useProject();
  return (
    <>
      <div className="card pad mt16" style={AMBER_CARD}>
        <KV w="84px" pairs={[['挂起时间', `${M.hhmm(d.at)}${item.run ? ` · 运行 #${item.run.run_no}` : ''}`], ['原因', d.reason], ['当时怎么处理', d.handled_as]]} />
      </div>
      {d.options?.length || d.allow_custom ? <Opts options={d.options} {...p} busy={busy} /> : (
        <div className="row mt16 wrap" style={{ gap: 8 }}>
          {(d.actions || []).includes('upload_text') ? <Button size="sm" kind="primary" icon="upload" onClick={() => navigate(pagePath('resources', pid), d.material ? { path: d.material.path } : undefined)}>上传文本版</Button> : null}
          {(d.actions || []).includes('use_generic') ? <Button size="sm" disabled={busy} onClick={() => act('use_generic')}>先按通用要求</Button> : null}
        </div>
      )}
    </>
  );
}

function StaleBody({ d, item, act, batch, staleCount, busy }) {
  const what = item.impact?.[0]?.label || '这一项';
  const lines = d.upstream_diff?.lines || [];
  const pageAction = M.stalePageAction(item, d);
  return (
    <>
      <div className="card pad mt16">
        <div className="sec-t"><Icon name="refresh" size={12} />上游改了什么</div>
        <div className="diff">
          <div className="h">{d.upstream_diff?.title}</div>
          {lines.map((l, i) => <div key={i} className={{ del: 'd', add: 'a', header: 'h', note: 'h' }[l.kind]}>{l.text}</div>)}
        </div>
        <div className="sec-t" style={{ marginTop: 16 }}><Icon name="flask" size={12} />这个{what}受到的影响</div>
        <KV w="64px" pairs={[['原预期', d.impact?.expected_before], ['现在', d.impact?.now], [what === '场景' ? '推演' : '处理', d.impact?.action]]} />
      </div>
      <div className="row mt16">
        <Button kind="primary" size="sm" icon="refresh" disabled={busy} onClick={() => act('refresh')}>{pageAction?.label || `刷新这个${what}`}</Button>
        {staleCount > 1 ? <Button size="sm" disabled={busy} onClick={() => batch({ action: 'refresh_stale' })}>全部刷新 {staleCount} 项</Button> : null}
        <Button size="sm" kind="ghost" disabled={busy} onClick={() => act('keep_stale')}>先不管，保持过期</Button>
      </div>
    </>
  );
}

const NOT_RESUMABLE = { inputs_changed: '输入已经变了，按新版从头做', node_upgraded: '这一步的能力已经升级，按新版从头做' };
function ResumableBody({ d, act, busy }) {
  const { api } = useApp();
  const { pid } = useProject();
  const [conv, setConv] = useState('');
  useEffect(() => {
    let alive = true;
    api.conversations(pid).then((r) => { if (alive) setConv((r.items || []).find((c) => c.id === d.conversation_id)?.title || ''); }).catch(() => {});
    return () => { alive = false; };
  }, [api, pid, d.conversation_id]);
  const why = d.interrupted?.reason === 'restart' ? `服务在 ${M.hhmm(d.interrupted.at)} 重启，这一步没有正常结束` : d.interrupted?.reason_text;
  return (
    <div className="card pad mt16" style={AMBER_CARD}>
      <KV w="72px" pairs={[
        ['原因', why || '—'], ['中断位置', d.phase?.label || '—'], ['已保存', savedText(d.saved)],
        ['怎么继续', d.resumable ? '从中断处接着做' : NOT_RESUMABLE[d.not_resumable_reason] || '按新版从头做'], ['所在会话', conv || '—'],
      ]} />
      <div className="row mt16">
        <Button size="sm" kind="ghost" disabled={busy} onClick={() => act('abandon')}>放弃，从头再来</Button><span className="sp" />
        <Button size="sm" kind="primary" icon="play" disabled={busy} onClick={() => act('resume')}>{d.resumable ? `从步骤 ${d.phase?.index} 续跑` : '按新版重新做'}</Button>
      </div>
    </div>
  );
}

const ACTION_LABEL = { dismiss: '忽略', discard: '撤回这一轮', migrate: '迁移', send_to_assistant: '交给助手处理', resolve: '去处理' };
function GenericBody({ item, act, busy }) {
  return (
    <div className="row mt16 wrap" style={{ gap: 8 }}>
      {(item.actions || []).filter((a) => ACTION_LABEL[a]).map((a) => <Button key={a} size="sm" kind={a === 'dismiss' ? 'ghost' : 'soft'} disabled={busy} onClick={() => act(a)}>{ACTION_LABEL[a]}</Button>)}
    </div>
  );
}

function FindingsBody({ item, d, act, busy }) {
  return (
    <div className="col g12 mt16">
      {d?.messages?.length ? <ul>{d.messages.map((message, index) => <li key={index} className="sm mb8"><BgText text={message} /></li>)}</ul>
        : <Note tone="gray">暂无检查明细，请查看本轮改动中的检查结果。</Note>}
      <GenericBody item={item} act={act} busy={busy} />
    </div>
  );
}

function ReportBody({ item, d, act, busy }) {
  const { pid } = useProject();
  const reportId = d?.report_id || item.id.replace(/^report:/, '');
  const href = hrefFor(pagePath('reports', pid), { report: reportId });
  return (
    <div className="col g12 mt16">
      <p className="sm muted">以下是原报告中仍待处理的问题。复核结论需更新原报告的状态并应用后，才会清除待处理提示。</p>
      {d?.items?.length ? (
        <ol className="ib-report-items">
          {d.items.map((entry) => (
            <li key={entry.id} className="card pad">
              <div className="row g8 mb8"><Chip sm tone={entry.level === 'error' ? 'red' : 'amber'}>{entry.level === 'error' ? '错误' : '警告'}</Chip><span className="xs muted">待处理 · 第 {entry.id} 项</span></div>
              <div className="sm"><BgText text={entry.text} /></div>
              {entry.location?.label ? <p className="xs muted mt8">涉及条目：{entry.location.label}</p> : null}
              {!entry.location?.target ? <p className="xs muted mt8">原引用无法定位到当前条目，需要复核是否已失效。</p> : null}
            </li>
          ))}
        </ol>
      ) : <Note tone="gray">暂无可展示的问题明细，请打开完整报告查看原文。</Note>}
      <div className="row g8 wrap">
        <a className="link sm" href={href}>查看完整报告{d?.has_more ? `（共 ${d.pending} 项）` : ''}</a>
      </div>
      <GenericBody item={item} act={act} busy={busy} />
    </div>
  );
}

function ConflictBody({ d, act, busy }) {
  const [choices, setChoices] = useState({});
  const plan = M.conflictPlan(d?.entities, choices);
  return (
    <div className="col g12 mt16">
      <Note tone="amber">逐项选择保留当前版本的修改，或这一轮助手的修改。未选择前不会合入。</Note>
      {(d?.entities || []).map((entity) => (
        <fieldset key={entity.id} className="card pad">
          <legend className="sm b">{entity.label || entity.name || entity.key}</legend>
          <div className="row wrap g12">
            {[['mainline', '保留当前版本'], ['changeset', '保留这一轮的修改']].map(([keep, label]) => (
              <label key={keep} className="row g4">
                <input type="radio" name={`conflict-${entity.id}`} checked={choices[entity.id] === keep}
                  disabled={busy} onChange={() => setChoices((value) => ({ ...value, [entity.id]: keep }))} />{label}
              </label>
            ))}
          </div>
        </fieldset>
      ))}
      <div className="row"><Button kind="primary" disabled={busy || !!plan.error}
        onClick={() => act(plan.action, plan.body)}>解决冲突并合入</Button></div>
    </div>
  );
}

function Detail({ view, sub, ...p }) {
  const { pid } = useProject();
  const { item, detail: d } = view;
  const [cls, icon] = M.kindStyle(item.kind);
  const title = sub ? sub.summary || sub.question : item.title;
  const scope = sub ? sub.slice : item.slice;
  const scopeName = sliceName(scope?.id, scope?.name);
  const age = sub ? M.ageText({ run: { ...item.run, at: sub.at } }) : M.ageText(item);
  let body = null;
  if (sub) body = <ReviewBody d={sub} item={item} sub {...p} />;
  else if (item.kind === 'decision') body = <DecisionBody q={d} {...p} />;
  else if (item.kind === 'change_list') body = <ChangeListBody key={item.id} d={d} act={p.act} batch={p.batch} busy={p.busy} />;
  else if (item.kind === 'review' && d?.group) body = <HighBody d={d} act={p.act} openSub={p.openSub} busy={p.busy} />;
  else if (item.kind === 'review') body = <ReviewBody d={d} item={item} {...p} />;
  else if (item.kind === 'suspension') body = <SuspensionBody d={d} item={item} {...p} />;
  else if (item.kind === 'scenario_failure') body = (
    <div className="card pad mt16">
      <p>{d.reason}</p>
      <Button size="sm" kind="primary" onClick={() => navigate(pagePath('scenarios', pid), { key: d.key })}>查看场景并复核</Button>
    </div>
  );
  else if (item.kind === 'stale') body = <StaleBody d={d} item={item} act={p.act} batch={p.batch} staleCount={p.staleCount} busy={p.busy} />;
  else if (item.kind === 'resumable') body = <ResumableBody d={d} act={p.act} busy={p.busy} />;
  else if (item.kind === 'report') body = <ReportBody item={item} d={d} act={p.act} busy={p.busy} />;
  else if (item.kind === 'check_findings') body = <FindingsBody item={item} d={d} act={p.act} busy={p.busy} />;
  else if (item.kind === 'format_migration') body = <div className="col g12 mt16"><KV pairs={[["当前格式", d?.from || '未知'], ["目标格式", d?.to || '未知']]} /><GenericBody item={item} act={p.act} busy={p.busy} /></div>;
  else if (item.kind === 'changeset_conflict') body = <ConflictBody key={`${item.id}:${JSON.stringify(d?.entities)}`} d={d} act={p.act} busy={p.busy} />;
  else body = <GenericBody item={item} act={p.act} busy={p.busy} />;
  return (
    <>
      {sub ? <a className="link sm row g4" style={{ marginBottom: 8 }} onClick={p.closeSub}><Icon name="arrowl" size={12} />返回{item.title.replace(/，.*$/, '')}</a> : null}
      <div className="row">
        <span className={cx('chip', `k-${cls}`)} style={{ border: 0 }}><Icon name={icon} />{item.kind_label}</span>
        <span className="muted sm">{[scopeName, age].filter(Boolean).join(' · ')}</span>
      </div>
      <h1>{title}</h1>
      {body}
    </>
  );
}

// 「自主构建复核」筛选带上的运行汇总条
function RunBanner({ s, onSlices, onAcceptHigh, busy }) {
  const nums = [[s.decisions, '自动决策'], [s.high_confidence, '高置信'], [s.needs_look, '需看'], [s.suspended, '挂起的问题'], [s.assumptions, '假设']];
  const pending = s.high_confidence_pending ?? s.high_confidence;
  return (
    <div className="g2-l4b">
      <span className="tile"><Icon name="bot" size={18} /></span>
      <div style={{ minWidth: 0 }}><div className="b">自主构建 · 运行 #{s.run_no}</div><div className="xs muted">{M.summarySub(s)}</div></div>
      <div className="nums">{nums.map(([b, t]) => <div key={t}><b>{b ?? '—'}</b><span>{t}</span></div>)}</div>
      <span className="sp" />
      <Button size="sm" icon="layers" onClick={onSlices}>运行结果</Button>
      <Button size="sm" kind="primary" icon="check" disabled={busy || !pending} onClick={onAcceptHigh}>{pending ? `一键接受高置信 ${pending} 项` : '高置信已全部接受'}</Button>
    </div>
  );
}

// 运行结果（AB-16）：查看改动、回退到运行前（AB-17）；F8 之前按段跑的运行每段一行
function SliceResults({ open, onClose, runId, onReverted }) {
  const { api } = useApp();
  const { pid } = useProject();
  const [r, setR] = useState(null);
  const [busy, setBusy] = useState(null);
  const load = useCallback(() => api.autobuildReport(pid, runId).then(setR), [api, pid, runId]);
  useEffect(() => { if (open && runId) load().catch((e) => { toast(errorText(e), 'alert'); setR(null); }); }, [open, runId, load]);
  const revert = async (row) => {
    setBusy(row.slice_id);
    try {
      const x = await api.revertAutobuildSlice(pid, runId, row.slice_id);
      toast(`已把「${row.name}」回退到运行前（${x.reverted_to_version_label}），并保存为新版本 ${x.version_label}`, 'undo');
      await load();
      onReverted?.();
    } catch (e) {
      toast(errorText(e), 'alert');
    } finally {
      setBusy(null);
    }
  };
  const span = r ? `${M.hhmm(r.started_at)} – ${M.hhmm(r.ended_at)}` : '';
  const multi = multiSlice((r?.slices || []).map((row) => row.slice_id));
  const scenarios = (r?.slices || []).some((row) => row.scenarios?.total);
  return (
    <Modal open={open} onClose={onClose} icon="layers" w={860} title={`运行 #${r?.run_no ?? ''} · 运行结果`} sub={r ? M.summarySub({ ...r, cost: null }) : ''}>
      {r ? (
        <>
          <div className="tbl-wrap">
            <table className="tbl compact">
              <thead><tr><th>{multi ? '分段' : ''}</th><th>结果</th><th>产出</th>{scenarios ? <th>场景</th> : null}<th>运行后</th><th /></tr></thead>
              <tbody>
                {r.slices.map((row) => (
                  <tr key={row.slice_id}>
                    <td><b style={{ fontWeight: 600 }}>{unitTitle(row.slice_id, row.name)}</b></td>
                    <td><Chip tone={row.reverted || row.result === 'skipped' ? 'gray' : /部分/.test(row.result_text) ? 'amber' : 'indigo'} sm>{row.result_text}</Chip></td>
                    <td className="muted">{row.produced_text}</td>
                    {scenarios ? <td className="num">{row.scenarios?.total ? `${row.scenarios.passed} / ${row.scenarios.total}` : '—'}</td> : null}
                    <td><span className="tag">{row.version_label}</span></td>
                    <td>
                      <span className="row g4">
                        <Button size="xs" onClick={() => { onClose(); navigate(pagePath('versions', pid), { v: row.version_label, run: runId, slice: row.slice_id }); }}>查看改动</Button>
                        <Button size="xs" kind="ghost" disabled={!row.revertible || !!busy} onClick={() => revert(row)}>回退到运行前</Button>
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="mt12"><Note tone="gray" icon="undo">{multi ? '回退只影响这一段，另存为新版本' : '回退这次运行的修改，另存为新版本'}</Note></div>
        </>
      ) : <div className="sm muted">{span || '正在读取…'}</div>}
    </Modal>
  );
}

function SortButton({ sort, setSort }) {
  const [open, setOpen] = useState(false);
  const ref = useRef(null);
  useOutside(ref, () => setOpen(false), open);
  return (
    <span ref={ref}>
      <Button icon="sortd" size="sm" kind="ghost" title="排序" onClick={() => setOpen((v) => !v)} />
      {open ? (
        <Menu
          className="ib-sort"
          items={M.SORTS.map(([k, t]) => ({ label: t, icon: k === sort ? 'check' : 'dot', onClick: () => setSort(k) }))}
          onPick={() => setOpen(false)}
        />
      ) : null}
    </span>
  );
}

export default function InboxPage({ route }) {
  const { api } = useApp();
  const { pid, subscribe } = useProject();
  const q = route?.query || {};
  const validFilter = (f) => (M.FILTERS.some(([k]) => k === f) ? f : 'all');
  const [filter, setFilter] = useState(validFilter(q.filter));
  const [sort, setSort] = useState('default');
  const [dataState, setDataState] = useState(null);
  const [dataKey, setDataKey] = useState('');
  const data = dataKey === `${pid}:${filter}` ? dataState : null;
  const listRequest = useRef(0);
  const [cur, setCur] = useState(null);
  const reportItem = q.report ? `report:${q.report}` : null;
  const [want, setWant] = useState({ item: q.item || reportItem, entry: q.entry || null });
  const [detail, setDetail] = useState(null);
  const [detailKey, setDetailKey] = useState('');
  const [detailError, setDetailError] = useState(null);
  const [rev, setRev] = useState(0);
  const [sub, setSub] = useState(null);
  const [sel, setSel] = useState(null);
  const [text, setText] = useState(null);
  const inputRef = useRef(null);
  const [busy, setBusy] = useState(false);
  const [slices, setSlices] = useState(false);
  const subWant = useRef(null);
  const shownId = useRef(null);

  const load = useCallback(() => {
    const request = ++listRequest.current;
    return api.inbox(pid, { filter, limit: 200 }).then((value) => {
      if (request === listRequest.current) { setDataState(value); setDataKey(`${pid}:${filter}`); }
    });
  }, [api, pid, filter]);
  useEffect(() => {
    load().catch((e) => toast(errorText(e), 'alert'));
    return () => { listRequest.current += 1; };
  }, [load]);
  useEffect(() => subscribe((env) => {
    if (['inbox.updated', 'autobuild.finished', 'workspace.changed'].includes(env.type)) {
      load().catch(() => {});
      setRev((value) => value + 1);
    }
  }), [subscribe, load]);
  // 从别的页面带着 filter / item / entry 跳过来
  useEffect(() => {
    if (q.filter) setFilter(validFilter(q.filter));
    if (q.report) setFilter('all');
    if (q.item || q.entry || reportItem) setWant({ item: q.item || reportItem, entry: q.entry || null });
  }, [q.filter, q.item, q.entry, reportItem]); // eslint-disable-line react-hooks/exhaustive-deps

  const items = useMemo(() => M.sortItems(data?.items, sort), [data, sort]);

  useEffect(() => {
    if (!data) return;
    const ids = items.map((x) => x.id);
    if (want.item || want.entry) {
      let id = want.item && ids.includes(want.item) ? want.item : null;
      if (!id && want.entry) {
        id = ids.find((x) => x === `review:${want.entry}`) || null;
        const hi = items.find((x) => x.high_confidence);
        if (!id && hi) { id = hi.id; subWant.current = want.entry; }
      }
      if (!id && filter !== 'all') { setFilter('all'); return; }
      setWant({ item: null, entry: null });
      if (id) { setCur(id); return; }
    }
    if (!cur || !ids.includes(cur)) setCur(ids[0] || null);
  }, [data, items]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!cur) { setDetail(null); return undefined; }
    let alive = true;
    setDetailError(null);
    api.inboxItem(pid, cur).then((d) => {
      if (!alive) return;
      const current = M.answerDetail(d, d.detail);
      // 换了一项才重置选择；同一项刷新（接受了一条变更点等）保留
      if (shownId.current !== `${pid}:${d.id}`) {
        shownId.current = `${pid}:${d.id}`;
        setText(null);
        const s = subWant.current && current?.group ? current.entries.find((e) => e.id === subWant.current) || null : null;
        subWant.current = null;
        setSub(s);
        if (s) setSel(M.adoptedIndex(s.options, s.chosen));
        else setSel(d.kind === 'review' && !current?.group ? M.adoptedIndex(M.optionsOf(d, current), current?.chosen) : null);
      }
      setDetail({ ...d, detail: current });
      setDetailKey(`${pid}:${cur}`);
    }).catch((e) => {
      if (!alive) return;
      setDetailError({ key: `${pid}:${cur}`, text: errorText(e) });
      if (e.status === 404) load().catch(() => {});
      else toast(errorText(e), 'alert');
    });
    return () => { alive = false; };
  }, [api, pid, cur, rev]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { document.querySelector('.g2-qi.g2-sel')?.scrollIntoView({ block: 'nearest' }); }, [cur]);

  const view = data && items.some((item) => item.id === cur) && detail && detail.id === cur && detailKey === `${pid}:${cur}`
    ? { item: detail, detail: sub || detail.detail } : null;
  const currentDetailError = detailError?.key === `${pid}:${cur}` ? detailError.text : '';
  const curItem = items.find((x) => x.id === cur);
  const opts = view ? M.optionsOf(sub ? { kind: 'review' } : view.item, view.detail) : [];
  const allowCustom = !!view?.detail?.allow_custom;
  const keys = M.keyHints(opts, allowCustom);

  const goNext = (next) => setCur(M.afterResolve(items, cur, next));
  const act = async (action, body = {}, { silent } = {}) => {
    if (!view || busy) return false;
    if (action === 'view_scenario' && view.item.kind === 'scenario_failure') {
      navigate(pagePath('scenarios', pid), { key: view.detail.key });
      return true;
    }
    const pageAction = action === 'refresh' ? M.stalePageAction(view.item, view.detail) : null;
    if (pageAction) {
      navigate(pagePath(pageAction.page, pid));
      return true;
    }
    setBusy(true);
    try {
      if (sub) {
        if (action === 'accept') await api.acceptLedgerEntry(pid, sub.id);
        else await api.rejudgeLedgerEntry(pid, sub.id, body);
        toast(...DONE_TOAST[action === 'accept' ? 'accept' : 'rejudge']);
        setSub(null);
        setSel(null);
        setText(null);
        setRev((x) => x + 1);
        await load();
        return true;
      }
      const r = await api.inboxAction(pid, cur, { action, ...body });
      if (r.result?.page) {
        navigate(pagePath(r.result.page, pid));
        return true;
      }
      if (!silent) {
        if (action === 'revert_slice') toast(`已回退到运行前（${r.result?.reverted_to_version_label || ''}），并保存为新版本 ${r.result?.version_label || ''}`, 'undo');
        else if (DONE_TOAST[action]) toast(...DONE_TOAST[action]);
        else toast(`已处理：${view.item.title.slice(0, 16)}…`, 'check');
      }
      if (r.resolved) {
        goNext(r.next_item_id);
        await load();
      } else setRev((x) => x + 1);
      return true;
    } catch (e) {
      toast(errorText(e), 'alert');
      return false;
    } finally {
      setBusy(false);
    }
  };
  const batch = async (body) => {
    setBusy(true);
    try {
      const r = await api.inboxBatch(pid, body);
      const skipped = r.skipped?.length ? `，${r.skipped.length} 项把握不够高要单独确认` : '';
      if (body.action === 'accept_high_confidence') toast(`已接受 ${r.accepted} 项`, 'check');
      else if (body.action === 'refresh_stale') {
        const reasons = [...new Set((r.skipped || []).map((item) => item.reason).filter(Boolean))];
        toast([r.accepted ? `已开始刷新 ${r.accepted} 项` : '没有可自动刷新的事项', ...reasons].join('；'), 'refresh');
      }
      else toast(`已接受 ${r.accepted} 项${skipped}`, 'check');
      setRev((x) => x + 1);
      await load();
    } catch (e) {
      toast(errorText(e), 'alert');
    } finally {
      setBusy(false);
    }
  };

  const pick = (i) => {
    if (busy || !opts[i]) return;
    setSel((previous) => M.toggleOption(previous, i, opts, !sub && view?.item.kind === 'decision' && !!view?.detail.multi));
    if (!view?.detail.multi) setText(null);
  };
  const writeAnswer = (value) => {
    if (!view?.detail.multi) setSel(null);
    setText(value);
  };
  const confirm = () => {
    if (!view || busy || currentDetailError) return;
    const plan = M.confirmPlan(sub ? { kind: 'review', actions: ['accept', 'rejudge'] } : view.item, view.detail, sel, text);
    if (plan.error) { toast(plan.error, 'alert'); return; }
    act(plan.action, plan.body);
  };
  const later = () => setCur(M.stepId(items, cur, 1));

  // 键盘：J/K、1–4、E、↵、Esc
  const keyRef = useRef(null);
  keyRef.current = (e) => {
    if (document.querySelector('.overlay,#palette.show')) return;
    const t = e.target;
    const inInput = !!t?.matches?.('input,textarea,select,[contenteditable="true"]');
    if (inInput && !t.dataset?.ibEdit) return;
    const a = M.keyAction({ key: e.key, shiftKey: e.shiftKey, metaKey: e.metaKey, ctrlKey: e.ctrlKey, altKey: e.altKey, isComposing: e.isComposing, inInput });
    if (!a) return;
    if (a.type === 'move') setCur(M.stepId(items, cur, a.dir));
    else if (a.type === 'pick') pick(a.index);
    else if (a.type === 'rewrite') {
      if (!allowCustom) return;
      inputRef.current?.focus();
    } else if (a.type === 'confirm') confirm();
    else if (a.type === 'cancel') {
      if (t === inputRef.current) { t.blur(); }
      else if (text != null) setText(null);
      else if (sub) setSub(null);
    } else return;
    e.preventDefault();
  };
  useEffect(() => {
    const h = (e) => keyRef.current?.(e);
    document.addEventListener('keydown', h);
    return () => document.removeEventListener('keydown', h);
  }, []);

  const counts = data?.counts;
  const today = data?.today;
  const summary = filter === 'autobuild_review' ? data?.autobuild_summary : null;
  const subUnit = sub && (sliceName(sub.slice?.id, sub.slice?.name) ? '分段' : isNodeUnit(sub.slice?.id) ? '步骤' : '');
  const impact = sub ? [...(subUnit ? [{ label: subUnit, items: [sub.slice.name] }] : []), ...(sub.affected?.length ? [{ label: '条目', items: sub.affected.map((x) => x.name || x.title) }] : [])] : view?.item.impact || [];
  const doneTotal = today ? today.total : 0;
  const pctDone = doneTotal ? Math.round((today.handled / doneTotal) * 100) : 0;

  return (
    <ShellP active="inbox" flush>
      <div className="g2-ibw">
        {summary ? <RunBanner s={summary} busy={busy} onSlices={() => setSlices(true)} onAcceptHigh={() => batch({ action: 'accept_high_confidence', run_id: summary.run_id })} /> : null}
        <div className="g2-ib">
          <div className="card" style={{ position: 'relative' }}>
            <div className="row" style={{ padding: '14px 14px 4px' }}>
              <b className="lg">待处理</b><span className="chip blue sm num">{counts?.total ?? '…'}</span><span className="sp" />
              <SortButton sort={sort} setSort={setSort} />
            </div>
            <div className="g2-fl">
              {M.FILTERS.map(([k, t]) => (
                <span key={k} className={k === filter ? 'on' : ''} onClick={() => setFilter(k)}>
                  {k === 'autobuild_review' ? <Icon name="bot" size={12} /> : null}{t} <i>{counts?.by_filter?.[k] ?? 0}</i>
                </span>
              ))}
            </div>
            <div className="scroll" style={{ flex: 1 }}>
              {!data ? <div className="sm muted" style={{ padding: 14 }}>正在读取…</div> : items.length ? items.map((it) => {
                const [cls, icon] = M.kindStyle(it.kind);
                return (
                  <div key={it.id} className={cx('g2-qi', it.id === cur && 'g2-sel')} onClick={() => setCur(it.id)}>
                    <div className={cx('g2-qic', `k-${cls}`)}><Icon name={icon} size={14} /></div>
                    <div style={{ minWidth: 0 }}>
                      <div className="g2-qt">{it.title}</div>
                      <div className="g2-qm"><span className={cx('chip sm', `k-${cls}`)}>{it.kind_label}</span>{it.slice?.name ? <><span>{it.slice.name}</span><span>·</span></> : null}<span>{M.ageText(it)}</span></div>
                    </div>
                  </div>
                );
              }) : <Empty icon="check" title="这一类都处理完了" />}
            </div>
          </div>
          <div className="card" style={{ position: 'relative' }}>
            <div className="g2-cf">
              {currentDetailError ? <div className="col g12 mb12"><div role="alert"><Note tone="amber">{currentDetailError}</Note></div><Button size="sm" onClick={() => setRev((value) => value + 1)}>重新读取详情</Button></div> : null}
              {view ? (
                <Detail
                  key={`${cur}:${sub?.id || ''}`}
                  view={view} sub={sub} sel={sel} onPick={pick} text={text} setText={writeAnswer} inputRef={inputRef}
                  allowCustom={allowCustom} title={view.detail?.question || view.item.title}
                  act={act} batch={batch} busy={busy || !!currentDetailError}
                  staleCount={counts?.by_filter?.stale || 0}
                  openSub={(l) => { setSub(l); setText(null); setSel(M.adoptedIndex(l.options, l.chosen)); }}
                  closeSub={() => { setSub(null); setSel(null); setText(null); }}
                />
              ) : data && !items.length ? <Empty icon="check" title="都处理完了" />
                : curItem && !currentDetailError ? <div className="sm muted">正在读取…</div> : null}
            </div>
            <div className="g2-cft">
              {keys && <span className="xs muted row g4">
                {opts.length > 0 && <><Kbd>1</Kbd>{opts.length > 1 && <>–<Kbd>{Math.min(opts.length, 4)}</Kbd></>} 选择</>}
                {keys.rewrite && <><Kbd>E</Kbd> 自己填写</>}
              </span>}
              <span className="sp" />
              <Button size="sm" kind="ghost" disabled={!view} onClick={later} title="J">稍后再说</Button>
              <Button size="sm" kind="primary" icon="check" disabled={!view || busy || !!currentDetailError} onClick={confirm} title="↵">{M.confirmLabel(sub ? { kind: 'review' } : view?.item, view?.detail)}</Button>
            </div>
          </div>
          <div className="col" style={{ gap: 14, minHeight: 0, overflow: 'auto' }}>
            <Card title="影响范围" icon="target">
              {impact.map((x) => (
                <div key={x.label} className="row sm" style={{ padding: '4px 0', alignItems: 'flex-start' }}>
                  <span className="muted" style={{ width: 40, flex: 'none' }}>{x.label}</span><span>{(x.items || []).join('、')}</span>
                </div>
              ))}
              {view ? null : <div className="xs muted">选中一项后显示</div>}
            </Card>
            <Card title="今天的进度" icon="trend">
              <div className="row"><b className="num" style={{ fontSize: 22 }}>{today?.handled ?? 0}</b><span className="muted">/ {doneTotal} 已处理</span><span className="sp" /><span className="xs muted">约 {today?.eta_minutes ?? 0} 分钟</span></div>
              <Prog p={pctDone} />
              <div className="col mt12" style={{ gap: 6 }}>
                {M.todayRows(today).map(([a, b]) => (
                  <div key={a} className="row sm" style={{ alignItems: 'flex-start', gap: 8 }}><span style={{ flex: 'none' }}>{a}</span><span className="muted grow" style={{ textAlign: 'right' }}>{b}</span></div>
                ))}
              </div>
            </Card>
          </div>
        </div>
      </div>
      <SliceResults open={slices} onClose={() => setSlices(false)} runId={summary?.run_id} onReverted={() => load().catch(() => {})} />
    </ShellP>
  );
}
