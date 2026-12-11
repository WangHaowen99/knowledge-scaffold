// 派出的子任务：时间线上一行的卡片（沿用旧版对话页的样式），整张可点，打开进度面板。
// 面板桌面在右侧、窄屏从底部弹出；打开时按 S-21 取全部步骤，之后跟着对话流里的实时更新
import {
  useContext, useEffect, useMemo, useState,
} from 'react';
import { useApp } from '../../app/context.js';
import { errorText } from '../../api/errors.js';
import { pagePath } from '../../app/router.js';
import { subagentStatus } from '../../state/conversation.js';
import { Drawer, Icon, cx } from '../../ui/index.jsx';
import { WbCtx } from './parts.jsx';
import {
  fmtElapsed, outcome, panelHead, panelSteps, processSteps, relatedReports, stepDetailHint, stepTime, summaryParts, thinkingText,
} from './subagentModel.js';

const SUB_TITLE = { done: '子任务完成', failed: '子任务失败', interrupted: '子任务已中断', timeout: '子任务执行超时' };
const SUB_ICON = { done: 'check', failed: 'alert', interrupted: 'pause', timeout: 'clock' };
// 没有小结时第二行的说法（同 develop 的子任务卡）
const END_HINT = { interrupted: '已中断，没有收到子代理的结果', timeout: '长时间没有响应，已判定执行超时' };
const PAGE = 200;
const PAGES_MAX = 5;

// 第二行：正在想就说想了多久，否则是正在做的那一步；做完了是小结的结论（明细在面板里）。会话已停下还没收到终态的显示已中断（ADR-0009）
export function SubagentCard({ s, ended = false }) {
  const { subagentPanel, setSubagentPanel } = useContext(WbCtx);
  const open = subagentPanel === s.task_id;
  const setOpen = (value) => setSubagentPanel?.(value ? s.task_id : null);
  const status = subagentStatus(s, ended);
  const over = Boolean(SUB_ICON[status]);
  const line = over ? (summaryParts(s.summary).head || END_HINT[status] || '')
    : s.thinking ? `思考中 · ${fmtElapsed(s.thinking.elapsed_ms)}`
      : (s.progress_text || '独立子代理执行中，主对话稍后汇总结果');
  return (
    <>
      <div
        className={cx('subagent-card', over ? status : 'running')}
        role="button"
        tabIndex={0}
        title="查看子任务进度"
        onClick={() => setOpen(true)}
        onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setOpen(true); } }}
      >
        <span className="subagent-icon">{over ? <Icon name={SUB_ICON[status]} size={14} /> : <span className="spin" />}</span>
        <span className="subagent-main">
          <span className="subagent-title">{SUB_TITLE[status] || '子任务运行中'} · {s.title}</span>
          {line ? <span className="subagent-hint">{line}</span> : null}
        </span>
        <Icon name="chev" size={14} className="subagent-go" />
      </div>
      <SubagentPanel open={open} onClose={() => setOpen(false)} sub={s} ended={ended} />
    </>
  );
}

// 打开期间每秒走一次表，用来显示已运行多久、思考了多久
function useNow(active) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return undefined;
    setNow(Date.now());
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [active]);
  return now;
}

function useSubagentSteps(open, taskId) {
  const { api } = useApp();
  const { pid, cid } = useContext(WbCtx);
  const [data, setData] = useState({ task: null, items: [], error: null, loading: false });
  useEffect(() => {
    if (!open || !taskId || !pid || !cid) return undefined;
    let alive = true;
    setData({ task: null, items: [], error: null, loading: true, taskId });
    (async () => {
      try {
        let cursor = '';
        let task = null;
        const items = [];
        for (let page = 0; page < PAGES_MAX; page += 1) {
          const r = await api.subagentSteps(pid, cid, taskId, { limit: PAGE, ...(cursor ? { cursor } : {}) });
          task = r.task;
          items.push(...(r.items || []));
          cursor = r.next_cursor;
          if (!cursor) break;
        }
        if (alive) setData({ task, items, error: null, loading: false, taskId });
      } catch (e) {
        if (alive) setData({ task: null, items: [], error: e, loading: false, taskId });
      }
    })();
    return () => { alive = false; };
  }, [api, pid, cid, taskId, open]);
  return data.taskId === taskId ? data : { task: null, items: [], error: null, loading: true };
}

export function SubagentPanel({
  open, onClose, sub, ended,
}) {
  const { api } = useApp();
  const { pid } = useContext(WbCtx);
  const [reports, setReports] = useState([]);
  useEffect(() => {
    if (!open || !pid) return undefined;
    let alive = true;
    setReports([]);
    api.reports(pid).then((r) => { if (alive) setReports(r.items || []); }).catch(() => {});
    return () => { alive = false; };
  }, [api, pid, open, sub.task_id]);
  const fetched = useSubagentSteps(open, sub.task_id);
  const status = subagentStatus(sub, ended);
  const running = !SUB_ICON[status];
  const now = useNow(open && running);
  const head = panelHead(sub, fetched.task, ended, now);
  const steps = useMemo(() => panelSteps(fetched.items, sub.steps), [fetched.items, sub.steps]);
  const result = sub.details || fetched.task?.details || sub.summary || fetched.task?.summary;
  const end = outcome(head.status, result);
  const shownSteps = processSteps(steps, result);
  const links = relatedReports(reports, sub.started_at || fetched.task?.started_at, sub.title);
  const thinking = running ? thinkingText(sub.thinking, now) : '';
  return (
    <Drawer open={open} onClose={onClose} icon="bot" title={sub.title} sub={head.text} w={460} className="sub-panel">
      {fetched.task?.brief || sub.brief ? <details className="sp-brief"><summary>任务说明</summary><div className="sp-say">{fetched.task?.brief || sub.brief}</div></details> : null}
      <div className="sp-sec">过程</div>
      {fetched.error ? <div className="note red"><Icon name="alert" /><div className="grow">{errorText(fetched.error)}</div></div> : null}
      {!steps.length && !thinking ? (
        <div className="xs muted">{fetched.loading ? '正在取子任务的过程…' : running ? '子任务刚开始，还没有动作' : '这个子任务没有记录到步骤'}</div>
      ) : null}
      <div className="sp-steps">
        {shownSteps.map((step) => <StepRow key={step.id} step={step} now={now} />)}
        {thinking ? (
          <div className="sp-step running">
            <span className="sp-ic"><span className="spin" /></span>
            <span className="sp-tx">{thinking}</span>
          </div>
        ) : null}
      </div>
      {end ? (
        <div className={cx('sp-end', end.tone)}>
          <div className="xs b">{end.label}</div>
          <div className="sm">{end.text}</div>
          {end.details.length ? <ul className="sp-end-list">{end.details.map((x, i) => <li key={i}>{x}</li>)}</ul> : null}
        </div>
      ) : null}
      <div className="sp-reports">
        {links.map((report) => <a key={report.id} className="link sm" href={`#${pagePath('reports', pid)}?report=${encodeURIComponent(report.id)}`}>{report.name || '查看检查报告'}</a>)}
        <a className="link sm" href={`#${pagePath('reports', pid)}`}>查看报告列表</a>
      </div>
    </Drawer>
  );
}

const STEP_ICON = { done: 'check', failed: 'alert' };

function StepRow({ step, now }) {
  const hint = stepDetailHint(step);
  if (step.kind === 'text') {
    return step.text?.length > 500 ? (
      <details className="sp-brief"><summary>展开过程说明（{step.text.length} 字）</summary>
        <div className="sp-say">{step.text}{hint ? <div className="xs muted">{hint}</div> : null}</div>
      </details>
    ) : <div className="sp-say">{step.text}{hint ? <div className="xs muted">{hint}</div> : null}</div>;
  }
  const time = stepTime(step, now);
  return (
    <div className={cx('sp-step', step.state)}>
      <span className="sp-ic">{STEP_ICON[step.state] ? <Icon name={STEP_ICON[step.state]} size={12} /> : <span className="spin" />}</span>
      <span className="sp-tx">{step.text || '一步操作'}{hint ? <span className="sp-truncated">{hint}</span> : null}</span>
      {time ? <span className="sp-t">{time}</span> : null}
    </div>
  );
}
