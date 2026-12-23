import { useViewState } from './viewState.js';
import React, { useEffect, useId, useRef, useState } from 'react';
import { api } from './api.js';
import {
  ACTIVE,
  RUN_TYPES,
  STATUS,
  comparisonHeadline,
  isSolverRun,
  needsAttention,
  optimizationState,
  packageName,
  packageVersions,
  passRate,
  resultCounts,
  runStartTime,
  mainScoreText,
  scoreText,
  shortId,
} from './domain.js';
import { Badge, Button, Empty, Heading, Icon, ResultBar, Segmented, Skeleton } from './ui.jsx';

// The table scrolls inside a clipped panel, so an open row menu is placed against the window instead, opening
// upwards when there is no room below; scrolling or resizing closes it rather than leaving it behind.
export function RowMenu({ label, children }) {
  const [place, setPlace] = useState(null);
  useEffect(() => {
    if (!place) return undefined;
    const close = () => {
      place.menu.open = false;
      setPlace(null);
    };
    window.addEventListener('scroll', close, true);
    window.addEventListener('resize', close);
    return () => {
      window.removeEventListener('scroll', close, true);
      window.removeEventListener('resize', close);
    };
  }, [place]);
  function toggle(event) {
    const menu = event.currentTarget;
    if (!menu.open) return setPlace(null);
    const anchor = menu.firstElementChild.getBoundingClientRect(),
      height = menu.lastElementChild.offsetHeight,
      upward = window.innerHeight - anchor.bottom < height + 8 && anchor.top > height + 8;
    setPlace({
      menu,
      style: {
        position: 'fixed',
        right: window.innerWidth - anchor.right,
        ...(upward ? { top: 'auto', bottom: window.innerHeight - anchor.top + 4 } : { top: anchor.bottom + 4 }),
      },
    });
  }
  return (
    <details className="action-menu" onToggle={toggle} onClick={(e) => e.stopPropagation()}>
      <summary aria-label={label}>
        <Icon name="more" />
      </summary>
      <div style={place?.style}>{children}</div>
    </details>
  );
}

const FILTERS = {
  all: () => true,
  active: (r) => ACTIVE.has(r.status),
  attention: needsAttention,
  ended: (r) => ['completed', 'failed', 'cancelled'].includes(r.status),
};

function CreateTaskButton({ navigate }) {
  const [open, setOpen] = useState(false);
  const container = useRef(null);
  const trigger = useRef(null);
  const optionsId = useId();

  useEffect(() => {
    if (!open) return undefined;
    function closeOutside(event) {
      if (!container.current?.contains(event.target)) setOpen(false);
    }
    document.addEventListener('pointerdown', closeOutside);
    return () => document.removeEventListener('pointerdown', closeOutside);
  }, [open]);

  return (
    <div
      className="task-create"
      ref={container}
      onBlur={(event) => {
        if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) setOpen(false);
      }}
      onKeyDown={(event) => {
        if (open && event.key === 'Escape') {
          setOpen(false);
          trigger.current?.focus();
        }
      }}
    >
      <Button
        ref={trigger}
        variant="primary"
        icon="plus"
        aria-expanded={open}
        aria-controls={optionsId}
        onClick={() => setOpen(!open)}
      >
        新建评测任务
        <span aria-hidden="true">▾</span>
      </Button>
      <div id={optionsId} className="task-create-options" hidden={!open}>
        <button type="button" onClick={() => navigate('/new')}>
          {RUN_TYPES.data}
          <small>根据参考答案评估问答结果</small>
        </button>
        <button type="button" onClick={() => navigate('/new?run_type=solver')}>
          {RUN_TYPES.solver}
          <small>验证求解工具调用与结果</small>
        </button>
      </div>
    </div>
  );
}

// The newest run's result: score and pass rate once it stopped, judging progress while it runs.
function ResultCell({ run }) {
  const counts = resultCounts(run.summary),
    running = ACTIVE.has(run.status),
    open = [
      counts.fail && `未通过 ${counts.fail}`,
      counts.partial && `部分 ${counts.partial}`,
      counts.error && `异常 ${counts.error}`,
      counts.manual && `待人工 ${counts.manual}`,
      counts.todo && `未执行 ${counts.todo}`,
    ].filter(Boolean);
  return (
    <td data-label="结果" className="result-cell">
      <div className="result-line">
        <ResultBar counts={counts} />
        {running ? (
          <span className="tabular">
            <b>{run.summary.judged}</b> / {run.summary.planned} 已判分
          </span>
        ) : (
          <span className="tabular">
            主分 <b>{mainScoreText(run.summary)}</b> · 加权 {scoreText(run.summary)} · 通过率 <b>{passRate(run.summary)}</b>
          </span>
        )}
      </div>
      {open.length > 0 && <small>{open.join(' · ')}</small>}
    </td>
  );
}

export function TaskCenter({ runs, loading, navigate, lastSync, searchState, setSearchState, onAction }) {
  const [tab, setTab] = useViewState('task_tab', 'all'),
    [search, setSearch] = useViewState('task_search', '');
  const [more, setMore] = useViewState('task_limit', 20);
  const [comparisons, setComparisons] = useState([]);
  useEffect(() => {
    let alive = true;
    api('/comparisons?limit=10')
      .then((res) => alive && setComparisons(res?.items || []))
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [lastSync]);
  const visible = runs.filter(
    (r) =>
      (FILTERS[tab] || FILTERS.all)(r) &&
      `${r.id} ${r.package_ref?.ontology_id || ''} ${packageName(r)} ${r.eval_set_name || r.solver_set_name || ''}`
        .toLowerCase()
        .includes(search.toLowerCase()),
  );
  const update = (value) => {
    if (value.tab !== undefined) setTab(value.tab);
    if (value.search !== undefined) setSearch(value.search);
    setMore(20);
  };
  return (
    <>
      <Heading
        title="评测任务"
        actions={runs.length > 0 && <CreateTaskButton navigate={navigate} />}
      >
        你发起的知识包评测，同一知识包的多次评测合并为一行。用户提交的问题在「用户反馈」中查看。
      </Heading>
      <div className="list-toolbar">
        <Segmented
          label="按状态筛选"
          value={tab}
          onChange={(value) => update({ tab: value })}
          items={[
            ['all', '全部', runs.length],
            ['active', '进行中', runs.filter(FILTERS.active).length],
            ['attention', '需处理', runs.filter(FILTERS.attention).length],
            ['ended', '已结束', runs.filter(FILTERS.ended).length],
          ]}
        />
        <label className="search-input">
          <Icon name="search" />
          <input
            aria-label="搜索知识包或任务编号"
            placeholder="搜索知识包或任务编号"
            value={search}
            onChange={(e) => update({ search: e.target.value })}
          />
        </label>
      </div>
      <section className={runs.length ? 'panel table-panel' : 'panel table-panel empty-task-panel'}>
        {loading && !runs.length ? (
          <Skeleton />
        ) : !visible.length ? (
          <Empty
            title={runs.length ? '没有符合条件的任务' : '还没有评测任务'}
            action={
              runs.length ? (
                <Button onClick={() => update({ tab: 'all', search: '' })}>清除筛选</Button>
              ) : (
                <CreateTaskButton navigate={navigate} />
              )
            }
          >
            {runs.length ? '调整筛选条件后再看看。' : '选择评测类型，开始创建第一条任务。'}
          </Empty>
        ) : (
          <div className="table-scroll">
            <table className="task-table">
              <thead>
                <tr>
                  <th>知识包</th>
                  <th>状态</th>
                  <th>结果</th>
                  <th>建模处理</th>
                  <th className="align-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {visible.slice(0, more).map((run) => {
                  const start = runStartTime(run),
                    handled = optimizationState(run),
                    status = run.case_wait ? ['等待用例名额', 'amber'] : STATUS[run.status];
                  return (
                    <tr key={run.id} className="clickable" onClick={() => navigate(`/runs/${run.id}`)}>
                      <td data-label="知识包">
                        <b className="package-name" title={run.package_ref?.ontology_id}>
                          {packageName(run)} <span className="version-tag">{packageVersions(run).base || '—'}</span>
                          {isSolverRun(run) && <Badge tone="blue">{RUN_TYPES.solver}</Badge>}
                        </b>
                        <small>
                          最近一次 {start ? `${start.date.slice(5)} ${start.time.slice(0, 5)}` : '—'}
                          {run.run_count > 1 ? ` · 共 ${run.run_count} 次评测` : ''}
                        </small>
                      </td>
                      <td data-label="状态">
                        <Badge tone={status?.[1]}>{status?.[0] || run.status}</Badge>
                        {needsAttention(run) && run.error?.message && (
                          <small className="status-reason" title={run.error.message}>
                            {run.error.message}
                          </small>
                        )}
                      </td>
                      <ResultCell run={run} />
                      <td data-label="建模处理">
                        {handled ? <Badge tone={handled.tone}>{handled.label}</Badge> : <span className="muted">—</span>}
                        {!!(run.pending_deliveries || run.historical_failures) && <Button variant="text" onClick={(e) => { e.stopPropagation(); navigate(`/runs/${run.id}?tab=history`); }}>待处理交付 {run.pending_deliveries || 0} 次 · 历史失败/异常 {run.historical_failures || 0} 次{run.history_limited ? '（最近 1000 次）' : ''}</Button>}
                      </td>
                      <td className="align-right">
                        <div className="row-actions">
                          <Button
                            variant={needsAttention(run) ? 'primary' : ''}
                            onClick={(e) => {
                              e.stopPropagation();
                              navigate(`/runs/${run.id}`);
                            }}
                          >
                            {ACTIVE.has(run.status) ? '查看进度' : needsAttention(run) ? '查看并处理' : '查看结果'}
                          </Button>
                          <RowMenu label={`任务 ${shortId(run.id)} 的更多操作`}>
                            {run.execution_kind !== 'mcp' && <button onClick={() => navigate(`/new?from=${run.id}`)}>
                              <Icon name="refresh" />
                              再次评测
                            </button>}
                            {!['completed', 'cancelled', 'failed', 'cancelling'].includes(run.status) && (
                              <button onClick={() => onAction('cancel', run)}>
                                <Icon name="stop" />
                                停止评测
                              </button>
                            )}
                            {!ACTIVE.has(run.status) && (
                              <button className="danger" onClick={() => onAction('delete', run)}>
                                <Icon name="trash" />
                                删除记录
                              </button>
                            )}
                          </RowMenu>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        <footer className="table-footer">
          <span>共 {visible.length} 个知识包</span>
          {visible.length > more && (
            <Button variant="text" onClick={() => setMore(more + 20)}>
              加载更多
            </Button>
          )}
          <span>
            {lastSync
              ? `每 5 秒自动更新 · 最近同步 ${lastSync.toLocaleTimeString('zh-CN', { hour12: false })}`
              : '等待同步'}
          </span>
        </footer>
      </section>
      {comparisons.length > 0 && (
        <section className="panel table-panel">
          <div className="section-title">
            <h3>对比评测任务（{comparisons.length}）</h3>
            <Button variant="text" onClick={() => navigate('/compare')}>查看全部对比</Button>
          </div>
          <div className="table-scroll">
            <table className="task-table">
              <thead>
                <tr>
                  <th>编号</th>
                  <th>知识包</th>
                  <th>用途</th>
                  <th>状态</th>
                  <th>结论</th>
                  <th className="align-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {comparisons.map((cmp) => (
                  <tr key={cmp.id} className="clickable" onClick={() => navigate(`/comparisons/${cmp.id}`)}>
                    <td>#{cmp.id.slice(0, 8)}</td>
                    <td>{cmp.ontology_id}</td>
                    <td>{cmp.purpose || 'explore'}</td>
                    <td><Badge tone={cmp.status === 'ready' ? 'green' : cmp.status === 'failed' ? 'red' : 'blue'}>{cmp.status}</Badge></td>
                    <td>{comparisonHeadline(cmp)}</td>
                    <td className="align-right">
                      <Button variant="text" onClick={(e) => { e.stopPropagation(); navigate(`/comparisons/${cmp.id}`); }}>查看对比</Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </>
  );
}
