import React, { useEffect, useRef, useState } from 'react';
import { allPages, api } from './api.js';
import {
  ACTIVE,
  ASSERTION_TITLES,
  ENDED,
  PHASES,
  RUN_TYPES,
  STATUS,
  VERDICTS,
  assertionNote,
  canResume,
  evidenceText,
  caseState,
  duration,
  datasetIssue,
  isSolverRun,
  packageName,
  packageVersions,
  passRate,
  queueMessage,
  resultCounts,
  runStartTime,
  runMappingInfo,
  mainScoreText,
  scoreText,
  shortId,
} from './domain.js';
import {
  Alert,
  Badge,
  Button,
  Empty,
  Heading,
  Icon,
  Modal,
  Progress,
  RESULT_PARTS,
  ResultBar,
  Segmented,
  Skeleton,
  Steps,
  Tabs,
  useAction,
} from './ui.jsx';
import { ArtifactPanel, DeliveryCard, DeliveryContent, RunHistory } from './RunOutputs.jsx';
import { useViewState } from './viewState.js';
import { RowMenu } from './TaskCenter.jsx';

const RUNNING_CASE = ['executing', 'unknown', 'answer_ready'];
const ANSWER_STATUS = {
  incomplete: '回答未完成',
  missing_input: '缺少必要输入',
  unnecessary_clarification: '无必要追问',
  unverifiable: '回答待核实',
};
// Result parts and the case filter each one opens.
const PART_FILTER = { pass: 'pass', partial: 'partial', fail: 'fail', error: 'errors', manual: 'manual', todo: 'pending' };

function caseMatches(item, filter) {
  const state = caseState(item);
  if (filter === 'all') return true;
  if (filter === 'active') return RUNNING_CASE.includes(state);
  if (filter === 'errors') return ['execution_error', 'judge_error'].includes(state);
  if (filter === 'pending') return ['pending', 'cancelled'].includes(state);
  return state === filter;
}

export function RunDetail({ id, navigate, onAction, onChanged }) {
  const [run, setRun] = useState(null),
    [cases, setCases] = useState([]),
    [loading, setLoading] = useState(true),
    [syncError, setSyncError] = useState(''),
    [fatal, setFatal] = useState(''),
    [lastSync, setLastSync] = useState(null);
  const [tab, setTab] = useViewState('tab', 'cases'),
    [filter, setFilter] = useViewState('filter', 'all'),
    [search, setSearch] = useViewState('search', ''),
    [limit, setLimit] = useViewState('limit', 20),
    [selected, setSelected] = useState(null),
    [copyMessage, setCopyMessage] = useState(''),
    [historyTotal, setHistoryTotal] = useState(null);
  const generation = useRef(0),
    lock = useRef(false),
    rowRefs = useRef(new Map());
  async function refresh() {
    if (lock.current) return;
    lock.current = true;
    const version = generation.current;
    try {
      const [r, items] = await Promise.all([api(`/runs/${id}`), allPages(`/runs/${id}/results`)]);
      if (generation.current !== version) return;
      setRun(r);
      setCases(items);
      setSyncError('');
      setFatal('');
      setLastSync(new Date());
    } catch (e) {
      if (generation.current === version) {
        if (e.status === 404) setFatal('任务不存在或无权访问');
        else setSyncError(e.message);
      }
    } finally {
      if (generation.current === version) {
        lock.current = false;
        setLoading(false);
      }
    }
  }
  useEffect(() => {
    refresh();
    const timer = setInterval(() => {
      if (document.visibilityState === 'visible') refresh();
    }, 5000);
    const visible = () => {
      if (document.visibilityState === 'visible') refresh();
    };
    document.addEventListener('visibilitychange', visible);
    return () => {
      generation.current += 1;
      clearInterval(timer);
      document.removeEventListener('visibilitychange', visible);
    };
  }, [id]);
  const active = run && ACTIVE.has(run.status),
    summary = run?.summary,
    counts = resultCounts(summary);
  const visible = cases.filter((c) => caseMatches(c, filter) && [c.question, c.name, c.case_id, c.solver_key].filter(Boolean).join(' ').toLowerCase().includes(search.toLowerCase()));
  function showCases(value) {
    setTab('cases');
    setFilter(value);
    setLimit(20);
  }
  function locate() {
    const index = cases.findIndex((c) => RUNNING_CASE.includes(c.status));
    if (index < 0) return;
    setTab('cases');
    setFilter('all');
    setSearch('');
    setLimit(Math.max(limit, Math.ceil((index + 1) / 20) * 20));
    requestAnimationFrame(() =>
      requestAnimationFrame(() =>
        rowRefs.current.get(cases[index].id)?.scrollIntoView({
          block: 'nearest',
          behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
        }),
      ),
    );
  }
  async function copyLink() {
    try {
      await navigator.clipboard.writeText(`${location.origin}${location.pathname}#/runs/${id}`);
      setCopyMessage('详情链接已复制');
    } catch {
      setCopyMessage('复制不可用，请复制浏览器地址栏的任务链接');
    }
  }
  if (loading && !run) return <Skeleton />;
  if (fatal) return <Empty title={fatal}>请确认登录账号和任务地址。</Empty>;
  if (!run)
    return (
      <Empty
        title="任务暂时无法加载"
        action={
          <Button icon="refresh" onClick={refresh}>
            重试
          </Button>
        }
      >
        {syncError}
      </Empty>
    );
  const phaseIndex = run.phase === 'finished' ? 4 : PHASES.findIndex(([key]) => key === run.phase);
  const solver = isSolverRun(run);
  const mappingInfo = runMappingInfo(run);
  const current = cases.find((c) => RUNNING_CASE.includes(c.status));
  const versions = packageVersions(run),
    start = runStartTime(run),
    took = !active && duration(run),
    artifacts = run.artifacts || {},
    done = run.optimization?.status === 'modeling_done';
  const recoverable = canResume(run),
    stoppable = !ENDED.has(run.status) && run.status !== 'cancelling' && !recoverable;
  const next = [];
  if (recoverable && counts.todo)
    next.push([
      `${counts.todo} 条还没执行`,
      run.status === 'waiting_auth' ? '授权并继续' : '恢复并继续',
      () => onAction('resume', run, refresh),
    ]);
  if (counts.manual) next.push([`${counts.manual} 条待人工核实`, '查看', () => showCases('manual')]);
  if (counts.error) next.push([`${counts.error} 条执行或判分异常`, '查看', () => showCases('errors')]);
  if (counts.fail + counts.partial)
    next.push(
      artifacts.suggestions === 'ready'
        ? [`${counts.fail + counts.partial} 条没有通过`, solver ? '看修复指引' : '看优化建议', () => setTab('suggestions')]
        : [`${counts.fail + counts.partial} 条没有通过`, '查看', () => showCases('fail')],
    );
  if (run.delivery?.history?.cases || run.delivery?.history?.items)
    next.push([`仍有历史问题 ${run.delivery.history.cases} 条、建议 ${run.delivery.history.items} 条`, '查看历史交付内容', () => setTab('delivery')]);
  if (done && run.execution_kind !== 'mcp')
    next.push([
      `建模已发布 ${run.optimization.result?.version || '新版本'}`,
      '在新版本再次评测',
      () => navigate(`/new?from=${id}&release_id=${encodeURIComponent(run.optimization.result.release_id)}`),
    ]);
  const excluded = [counts.manual && `待人工 ${counts.manual}`, counts.error && `异常 ${counts.error}`, counts.todo && `未执行 ${counts.todo}`]
    .filter(Boolean)
    .join('、');
  return (
    <>
      <Heading
        title={
          <>
            <span title={run.id}>#{shortId(run.id)}</span> {packageName(run)} <span className="version-tag">{versions.base || '—'}</span>
            <Badge tone={STATUS[run.status]?.[1]}>{STATUS[run.status]?.[0] || run.status}</Badge>
            {solver && <Badge tone="blue">{RUN_TYPES.solver}</Badge>}
            {!solver && !run.gate_set && <Badge tone="neutral">评测集对建模可见</Badge>}
            {!solver && run.model?.model && run.judge?.model && String(run.model.model).toLowerCase() === String(run.judge.model).toLowerCase() && (
              <Badge tone="amber" title="问答模型与判分模型相同，存在同模型自评偏差风险">同模型自评风险</Badge>
            )}
          </>
        }
        actions={
          <>
            {stoppable ? (
              <Button variant="danger" icon="stop" onClick={() => onAction('cancel', run, refresh)}>
                停止评测
              </Button>
            ) : recoverable ? (
              <Button variant="primary" icon="play" onClick={() => onAction('resume', run, refresh)}>
                {run.status === 'waiting_auth' ? '授权并继续' : '恢复并继续'}
              </Button>
            ) : (
              run.execution_kind !== 'mcp' && ENDED.has(run.status) && (
                <Button variant="primary" icon="refresh" onClick={() => navigate(`/new?from=${id}`)}>
                  再次评测
                </Button>
              )
            )}
            <RowMenu label="更多操作">
              <button onClick={copyLink}>
                <Icon name="copy" />
                复制详情链接
              </button>
              {run.execution_kind !== 'mcp' && ENDED.has(run.status) && !recoverable && (
                <button onClick={() => navigate(`/new?from=${id}`)}>
                  <Icon name="refresh" />
                  再次评测
                </button>
              )}
              {run.status === 'completed' && !solver && run.origin !== 'consumer_feedback' && run.execution_kind !== 'mcp' && (
                <button onClick={() => navigate(`/compare?source_run_id=${id}`)}>
                  <Icon name="task" />
                  对比评测
                </button>
              )}
              {!ACTIVE.has(run.status) && (
                <button className="danger" onClick={() => onAction('delete', run, refresh)}>
                  <Icon name="trash" />
                  删除记录
                </button>
              )}
            </RowMenu>
          </>
        }
      >
        {[
          `评测集「${run.eval_set_name || '评测集快照'}」`,
          `数据源「${run.data_source_name || '不使用数据源'}」`,
          start && `${start.date.slice(5)} ${start.time.slice(0, 5)} ${run.queue && !run.started_at ? '提交' : '开始'}`,
          took && `用时 ${took}`,
          `任务 ${shortId(run.id)}`,
          run.summary?.inputs?.fingerprint?.consumer_runtime?.evaluation_isolation ? '消费隔离已确认' : null,
          active && lastSync && `自动更新中 · 最近同步 ${lastSync.toLocaleTimeString('zh-CN', { hour12: false })}`,
        ]
          .filter(Boolean)
          .join(' · ')}
      </Heading>
      {copyMessage && <Alert>{copyMessage}</Alert>}
      {run.mapping_snapshot && <Alert title="本轮 Mapping">
        {[mappingInfo.name, mappingInfo.version].filter(Boolean).join(' · ')}
      </Alert>}
      {syncError && (
        <Alert
          tone="amber"
          action={
            <Button icon="refresh" onClick={refresh}>
              重试同步
            </Button>
          }
        >
          未能刷新，仍保留最后一次成功数据。{syncError}
        </Alert>
      )}
      {(run.error || ['interrupted', 'waiting_auth'].includes(run.status)) && (
        <Alert
          tone={run.error?.code === 'configuration_changed' ? 'red' : 'amber'}
          title={
            datasetIssue(run)?.title || (run.error?.code === 'configuration_changed'
              ? '模型配置已变化，请创建新评测'
              : run.status === 'waiting_auth'
                ? '任务需要重新授权'
                : '本轮执行暂时中断，进度已保存')
          }
          action={
            recoverable ? (
              <Button variant="primary" onClick={() => onAction('resume', run, refresh)}>
                {run.status === 'waiting_auth' ? '授权并继续' : '恢复并继续'}
              </Button>
            ) : run.error?.code?.startsWith('graph_') && run.status !== 'cancelling' ? (
              <Button variant="primary" onClick={() => navigate(`/new?from=${id}`)}>
                重新创建并确认范围
              </Button>
            ) : run.status === 'cancelling' ? (
              <Button onClick={() => onAction('resume', run, refresh)}>继续停止对账</Button>
            ) : undefined
          }
        >
          {datasetIssue(run)?.message || run.error?.message || '请确认有效登录与依赖后恢复，恢复后只继续未完成的题目。'}
          {datasetIssue(run) && <Button variant="text" onClick={() => navigate('/data-sources')}>查看上传数据存储设置</Button>}
        </Alert>
      )}
      {run.case_wait && <Alert title="等待用例名额">其他任务的用例正在执行，名额释放后本轮自动推进。</Alert>}
      {run.queue && (
        <Alert title="任务已进入队列">
          {queueMessage(run.queue)}。满足条件后自动开始。
        </Alert>
      )}
      {run.status === 'cancelling' && (
        <Alert tone="amber" title="正在停止并核对远端状态">
          已经完成的回答与判分会保留。完成对账后才允许删除评测记录。
        </Alert>
      )}
      {run.queue ? null : active ? (
        <section className="panel progress-card">
          <Steps
            items={PHASES.map(([key, label, hint], i) => ({
              label,
              hint: key === 'cases' ? `${summary.judged} / ${summary.planned} 已判分` : hint,
              state: i < phaseIndex ? 'done' : i === phaseIndex ? 'current' : '',
            }))}
          />
          <div className="progress-line">
            <Progress value={summary.judged / (summary.planned || 1)} />
            <span className="tabular">
              <b>{summary.judged}</b> / {summary.planned} 已判分 · 已获得回答 {summary.executed} · 用例并发 {run.concurrency || '—'}
            </span>
            <Button variant="text" onClick={locate} disabled={!current}>
              定位执行中
            </Button>
          </div>
          {current && (
            <p className="muted">
              正在处理用例 {Number(current.id) + 1}：{current.question}
            </p>
          )}
        </section>
      ) : (
        <>
          <section className="panel result-card">
            <div className="result-score">
              <span>主分</span>
              <b>
                {mainScoreText(summary)}
                {summary.strict_score != null && <small>分</small>}
              </b>
              <p className="pass-rate">
                加权分 <b>{scoreText(summary)}</b> · 通过率 <b>{passRate(summary)}</b>
                <span className="tabular">
                  {counts.pass} / {summary.planned}
                </span>
              </p>
              <small>
                {summary.score == null
                  ? '没有有效用例，未形成有效评测（不是 0 分）'
                  : `主分是有效的 ${summary.valid} 条里通过的比例，部分通过记 0；加权分把部分通过记 0.5${excluded ? `；${excluded} 不计入` : ''}；通过率按全部 ${summary.planned} 条算`}
              </small>
            </div>
            <div className="result-split">
              <span>结果分布，点击可筛选下方用例</span>
              <ResultBar counts={counts} tall />
              <div className="result-legend">
                {RESULT_PARTS.filter(([key]) => key !== 'todo' || counts.todo).map(([key, title]) => (
                  <button
                    key={key}
                    type="button"
                    className={filter === PART_FILTER[key] && tab === 'cases' ? 'selected' : ''}
                    onClick={() => showCases(filter === PART_FILTER[key] ? 'all' : PART_FILTER[key])}
                  >
                    <i className={key} />
                    {title}
                    <b>{counts[key]}</b>
                  </button>
                ))}
              </div>
            </div>
            <div className="result-next">
              <span>接下来</span>
              {next.length ? (
                next.map(([text, label, act]) => (
                  <p key={text}>
                    {text}
                    <Button variant="text" onClick={act}>
                      {label}
                    </Button>
                  </p>
                ))
              ) : (
                <p>全部通过，没有需要处理的问题。</p>
              )}
            </div>
          </section>
          <DeliveryCard run={run} onChanged={refresh} navigate={navigate} />
        </>
      )}
      <Tabs
        label="执行详情"
        value={tab}
        onChange={setTab}
        items={[
          ['cases', '本轮用例结果', summary.planned],
          ['delivery', '交付内容'],
          ['report', '评测报告'],
          ['suggestions', solver ? '修复指引' : '优化建议'],
          ['history', '历史记录', historyTotal ?? undefined],
          ['config', '本轮配置'],
        ]}
      />
      {tab === 'cases' && (
        <>
          <div className="list-toolbar">
            <Segmented
              label="按结论筛选"
              value={filter}
              onChange={(value) => {
                setFilter(value);
                setLimit(20);
              }}
              items={[
                ['all', '全部', summary.planned],
                ...(active ? [['active', '执行中', cases.filter((c) => caseMatches(c, 'active')).length]] : []),
                ['fail', '未通过', counts.fail],
                ...(!solver ? [['partial', '部分通过', counts.partial], ['manual', '待人工', counts.manual]] : []),
                ...(counts.error ? [['errors', '异常', counts.error]] : []),
                ...(!['all', 'active', 'fail', 'partial', 'manual', 'errors'].includes(filter)
                  ? [[filter, VERDICTS[filter]?.[0] || '未执行', visible.length]]
                  : []),
              ]}
            />
            <label className="search-input">
              <Icon name="search" />
              <input
                aria-label="搜索用例问题"
                placeholder="搜索问题"
                value={search}
                onChange={(e) => {
                  setSearch(e.target.value);
                  setLimit(20);
                }}
              />
            </label>
          </div>
          <section className="panel table-panel">
            {!visible.length ? (
              <Empty
                title="没有符合条件的用例"
                action={
                  <Button
                    onClick={() => {
                      setFilter('all');
                      setSearch('');
                    }}
                  >
                    显示全部用例
                  </Button>
                }
              >
                可调整筛选，或等待执行结果更新。
              </Empty>
            ) : (
              <div className="table-scroll">
                <table className="case-table">
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>问题</th>
                      <th>结论</th>
                      <th>判分理由</th>
                      <th aria-label="打开" />
                    </tr>
                  </thead>
                  <tbody>
                    {visible.slice(0, limit).map((c) => {
                      const state = caseState(c),
                        view = VERDICTS[state] || VERDICTS.pending,
                        reason = (c.override || c.judgement)?.reason || c.answer_admission?.reason || c.execution_verification?.reason || c.error?.message || '';
                      return (
                        <tr
                          key={c.id}
                          ref={(el) => {
                            if (el) rowRefs.current.set(c.id, el);
                          }}
                          className={`clickable ${state === 'executing' ? 'current-case' : ''}`}
                          onClick={() => setSelected(c.id)}
                        >
                          <td className="case-index">{Number(c.id) + 1}</td>
                          <td>
                            <button
                              className="case-question"
                              onClick={(e) => {
                                e.stopPropagation();
                                setSelected(c.id);
                              }}
                            >
                              {solver ? `${c.name || c.case_id} · ${c.solver_key}` : c.question}
                            </button>
                            {solver && c.judgement?.code && <small className="danger">{c.judgement.code}</small>}
                          </td>
                          <td>
                            <Badge tone={view[1]}>{view[0]}</Badge>
                          </td>
                          <td className="case-reason" title={reason}>
                            {reason || <span className="muted">—</span>}
                          </td>
                          <td className="case-open">
                            <Icon name="right" />
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
            <footer className="table-footer">
              <span>
                已显示 {Math.min(limit, visible.length)} / {visible.length} 条
              </span>
              {visible.length > limit && (
                <Button variant="text" onClick={() => setLimit(limit + 20)}>
                  加载更多
                </Button>
              )}
            </footer>
          </section>
        </>
      )}
      {tab === 'delivery' && <DeliveryContent run={run} navigate={navigate} />}
      {tab === 'report' && (
        <ArtifactPanel
          run={run}
          kind="report"
          ready={artifacts.report === 'ready'}
          waiting={active ? '评测结束后自动生成。' : '评测结束且有用例结果后自动生成。'}
        />
      )}
      {tab === 'suggestions' && (
        <ArtifactPanel
          run={run}
          kind="suggestions"
          ready={artifacts.suggestions === 'ready'}
          waiting={
            artifacts.status === 'generating'
              ? (solver ? '正在生成修复指引。' : '判分模型正在归因，生成后这里自动显示。')
              : artifacts.suggestions_error || '评测结束后自动生成。'
          }
          note={
            <Alert>
              {solver ? '修复指引来自确定性断言结果，不使用判分模型。' : <>这些建议由判分模型 {artifacts.suggestions_model || run.judge?.model || ''} 生成，只作归因初稿。建模执行「评测优化」时会逐条复核后才修改知识包。</>}
            </Alert>
          }
        />
      )}
      {tab === 'history' && <RunHistory run={run} navigate={navigate} onTotal={setHistoryTotal} />}
      {tab === 'config' && (
        <section className="panel">
          <dl className="snapshot">
            <dt>任务标识</dt>
            <dd>{id}</dd>
            <dt>知识包</dt>
            <dd>{packageName(run)}</dd>
            <dt>知识包版本</dt>
            <dd>{versions.base || `—（基础版本 ID：${versions.baseId || '未知'}）`}</dd>
            <dt>评测快照版本</dt>
            <dd>{versions.snapshot || '未生成（直接使用发布版本）'}</dd>
            <dt>内容摘要</dt>
            <dd>
              <code>{run.package_ref?.package_digest}</code>
            </dd>
            <dt>数据源</dt>
            <dd>{run.data_source_name || '不使用数据源'}</dd>
            <dt>数据源修订</dt>
            <dd>{summary.inputs?.data_source_revision || '—'}</dd>
            {!solver && <>
              <dt>Mapping 名称</dt><dd>{mappingInfo.name}</dd>
              {mappingInfo.version && <><dt>Mapping 版本</dt><dd>{mappingInfo.version}</dd></>}
              {run.mapping_snapshot?.mapping_id && <><dt>Mapping 标识</dt><dd><code>{run.mapping_snapshot.mapping_id}</code></dd></>}
              {run.mapping && run.mapping_snapshot?.effective_digest && <><dt>Mapping 摘要</dt><dd><code>{run.mapping_snapshot.effective_digest}</code></dd></>}
            </>}
            <dt>工作空间</dt>
            <dd>
              {run.workspace
                ? (run.workspace_binding?.name || (run.managed_workspace ? '系统托管的评测工作空间' : '已绑定工作空间'))
                : '尚未分配工作空间'}
            </dd>
            <dt>{solver ? '求解验证集' : '评测集'}</dt>
            <dd>{(solver ? run.solver_set_name : run.eval_set_name) || '快照'}</dd>
            <dt>用例修订</dt>
            <dd>{run.case_revision}</dd>
            <dt>问答模型</dt>
            <dd>{run.model?.id || summary.model?.id || '默认问答模型'}</dd>
            <dt>并发数</dt>
            <dd>{run.concurrency || '—'}</dd>
            <dt>判分模型</dt>
            <dd>
              {solver ? '不使用（确定性断言）' : run.judge?.model || summary.judge?.model || '—'}
              {run.judge?.revision ? ` · 配置版本 ${run.judge.revision}` : ''}
            </dd>
          </dl>
          {summary.reproducibility_note && <Alert tone="amber">{summary.reproducibility_note}</Alert>}
        </section>
      )}
      {selected !== null && (
        <AnswerDrawer
          key={`${id}-${selected}`}
          run={run}
          caseId={selected}
          cases={visible.length ? visible : cases}
          onChange={setSelected}
          onClose={() => setSelected(null)}
          onSaved={async () => {
            await refresh();
            onChanged();
          }}
        />
      )}
    </>
  );
}

// 求解验证用例：判定来自确定性断言，展示断言结果与 consumer 公开证据，不提供人工改判
const EVIDENCE_LABELS = [
  ['job_id', '求解任务'],
  ['problem_type', '问题类型'],
  ['proof_label', '证明等级'],
  ['objectives', '目标值'],
  ['constraints_ok', '约束全部满足'],
  ['plan_artifact_ref', '方案引用'],
  ['verification_artifact_ref', '复核证据'],
  ['feasibility', '可行性'],
  ['result_artifact_ref', '结果引用'],
  ['verification_evidence_ref', '验证证据'],
  ['candidate_results_artifact_ref', '候选结果引用'],
  ['candidate_count', '候选数'],
  ['solver_tool', '求解工具'],
];
function QueryEvidence({ answer }) {
  const labels = { not_required: '无需查数', verified: '依据已核实', missing_query: '未执行必要查询',
    query_failed: '查询执行失败', unsupported: '依据不支持结论', unverifiable: '无法核实' };
  const verification = answer.execution_verification;
  return <div className="answer-block">
    <label>执行依据 · {labels[verification.status] || verification.status}</label>
    <p>{verification.reason}</p>
    {answer.answer_judgement && <p className="muted">答案内容原判：{VERDICTS[answer.answer_judgement.verdict]?.[0]} · {answer.answer_judgement.reason}</p>}
    <p className="muted">执行要求：{answer.execution_requirement?.mode} · {answer.execution_requirement?.source === 'explicit' ? '用例明确指定' : '自动识别'}。人工改判保留原始核验结果。</p>

  </div>;
}

function SolverEvidence({ answer }) {
  const evidence = answer.solver || {};
  const judgement = answer.judgement;
  return (
    <>
      <div className="answer-block">
        <label>求解操作</label>
        <p>
          {answer.name || answer.case_id} · {answer.solver_key}
        </p>
      </div>
      <div className="answer-block">
        <label>判定</label>
        {judgement ? (
          <>
            <Badge tone={VERDICTS[judgement.verdict]?.[1]}>{VERDICTS[judgement.verdict]?.[0]}</Badge>
            {judgement.code && <code> {judgement.code}</code>}
            <p>{judgement.reason}</p>
          </>
        ) : (
          <p>{answer.error?.message || VERDICTS[answer.status]?.[0] || '暂无判定'}</p>
        )}
      </div>
      {evidence.assertions?.length > 0 && (
        <div className="answer-block">
          <label>断言</label>
          <ul className="check-list">
            {evidence.assertions.map((item) => (
              <li key={item.name}>
                <Icon name={item.passed ? 'check' : 'info'} />
                {ASSERTION_TITLES[item.name] || item.name}
                {assertionNote(item) && ` · ${assertionNote(item)}`}
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="answer-block">
        <label>入参</label>
        <div className="answer-content">
          <pre>{JSON.stringify(answer.arguments ?? {}, null, 2)}</pre>
        </div>
      </div>
      {answer.expect && (
        <div className="answer-block">
          <label>期望结果</label>
          <div className="answer-content">
            <pre>{JSON.stringify(answer.expect, null, 2)}</pre>
          </div>
        </div>
      )}
      <div className="answer-block">
        <label>{answer.question_generated ? '提问（自动生成）' : '提问'}</label>
        <div className="answer-content">{answer.question}</div>
      </div>
      <div className="answer-block">
        <label>证据</label>
        <dl className="snapshot">
          {EVIDENCE_LABELS.filter(([key]) => evidence[key] != null && evidence[key] !== '').map(([key, label]) => (
            <React.Fragment key={key}>
              <dt>{label}</dt>
              <dd>
                <code>{evidenceText(evidence[key])}</code>
              </dd>
            </React.Fragment>
          ))}
        </dl>
      </div>
      <div className="answer-block">
        <label>Agent 回复</label>
        <div className="answer-content">{answer.answer || '尚未获得回复'}</div>
      </div>
    </>
  );
}

function CaseTrace({ run, caseId, answer }) {
  const [trace, setTrace] = useState(null);
  const { busy, error, act } = useAction();
  if (!answer.evidence?.remote_run_id) return null;
  return <div className="answer-block">
    <Button busy={busy} onClick={() => act(async () => {
      setTrace(await api(`/runs/${run.id}/results/${caseId}/evidence`));
    })}>查看执行轨迹</Button>
    {error && <Alert tone="red">{error}</Alert>}
    {trace && <div className="answer-content"><pre>{JSON.stringify(trace, null, 2)}</pre></div>}
  </div>;
}

function AnswerDrawer({ run, caseId, cases, onChange, onClose, onSaved }) {
  const [answer, setAnswer] = useState(null),
    [loading, setLoading] = useState(true),
    [verdict, setVerdict] = useState('pass'),
    [reason, setReason] = useState('');
  const { busy, error, act } = useAction(),
    live = useRef(true);
  async function load() {
    const value = await api(`/runs/${run.id}/results/${caseId}/answer`);
    if (live.current) setAnswer(value);
  }
  useEffect(() => {
    live.current = true;
    act(async () => {
      await load();
      setLoading(false);
    });
    return () => {
      live.current = false;
    };
  }, [caseId]);
  const solver = isSolverRun(run);
  const index = cases.findIndex((c) => String(c.id) === String(caseId)),
    canOverride = !solver && !ACTIVE.has(run.status) && !!answer?.answer,
    shown = answer && (answer.override || answer.judgement),
    drawerState = answer ? caseState(answer) : null,
    failures = answer?.trace?.tool_failures || [];
  async function saveOverride() {
    if (!reason.trim()) throw new Error('请填写改判原因');
    await api(`/runs/${run.id}/results/${caseId}/override`, {
      verdict,
      reason: reason.trim(),
      revision: run.revision,
    });
    setReason('');
    await load();
    await onSaved();
  }
  return (
    <Modal
      drawer
      title={
        <>
          用例 {Number(caseId) + 1}{solver ? ' · 断言与证据 ' : ' '}
          {drawerState && VERDICTS[drawerState] && <Badge tone={VERDICTS[drawerState][1]}>{VERDICTS[drawerState][0]}</Badge>}
        </>
      }
      onClose={onClose}
      footer={
        <>
          <Button icon="left" disabled={index <= 0 || busy} onClick={() => onChange(cases[index - 1].id)}>
            上一条
          </Button>
          <Button disabled={index < 0 || index >= cases.length - 1 || busy} onClick={() => onChange(cases[index + 1].id)}>
            下一条
            <Icon name="right" />
          </Button>
          <span className="muted footer-hint">
            {index + 1} / {cases.length}
          </span>
          {canOverride && (
            <Button variant="primary" busy={busy} onClick={() => act(saveOverride)}>
              保存改判
            </Button>
          )}
        </>
      }
    >
      {error && (
        <Alert
          tone="red"
          action={
            <Button busy={busy} onClick={() => act(load)}>
              重试
            </Button>
          }
        >
          {error}
        </Alert>
      )}
      {loading && !error ? (
        <Skeleton />
      ) : answer && solver ? (
        <><SolverEvidence answer={answer} /><CaseTrace key={caseId} run={run} caseId={caseId} answer={answer} /></>
      ) : (
        answer && (
          <>
            <div className="answer-block">
              <label>问题</label>
              <p className="answer-question">{answer.question}</p>
            </div>
            <div className="answer-block">
              <label>参考答案</label>
              <div className="answer-content">{answer.reference || '未填写参考答案，等待人工判定'}</div>
            </div>
            <div className="answer-block">
              <label>智能体回答</label>
              <div className="answer-content">
                {answer.answer ||
                  (answer.error?.message ? (
                    <span className="danger">未获得答案：{answer.error.message}</span>
                  ) : (
                    '尚未获得答案'
                  ))}
                {!answer.answer && ACTIVE.has(run.status) && (
                  <Button variant="text" busy={busy} onClick={() => act(load)}>
                    刷新答案
                  </Button>
                )}
              </div>
            </div>
            <div className="answer-block">
              <label>{answer.override ? '人工判定' : ANSWER_STATUS[answer.answer_admission?.status] || '判分理由'}</label>
              {shown ? <p>{shown.reason}</p> : <p>{answer.answer_admission?.reason || VERDICTS[drawerState]?.[0] || '暂无判定'}</p>}
              {answer.override && answer.judgement && (
                <p className="muted">
                  模型原判：{VERDICTS[answer.judgement.verdict]?.[0]} · {answer.judgement.reason}
                </p>
              )}
            </div>
            {answer.checks && answer.checks.status !== 'skipped' && (
              <div className="answer-block">
                <label>确定性代码检查（E-12） · <Badge tone={answer.checks.status === 'pass' ? 'green' : 'red'}>{answer.checks.status}</Badge></label>
                {(answer.checks.reasons || []).length > 0 && <p>{answer.checks.reasons.join('；')}</p>}
                {(answer.checks.values || []).length > 0 && (
                  <table className="data-table">
                    <thead>
                      <tr><th>指标</th><th>期望值</th><th>实际值</th><th>来源</th><th>结论</th></tr>
                    </thead>
                    <tbody>
                      {answer.checks.values.map((v, i) => (
                        <tr key={`${v.label}-${i}`}>
                          <td>{v.label}</td>
                          <td>{v.expected}{v.unit || ''}</td>
                          <td>{v.actual ?? '未提取'}{v.actual != null ? (v.unit || '') : ''}</td>
                          <td>{v.source}</td>
                          <td><Badge tone={v.ok ? 'green' : 'red'}>{v.ok ? '通过' : '未通过'}</Badge></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            )}
            {answer.execution_verification && <QueryEvidence answer={answer} />}
            <CaseTrace key={caseId} run={run} caseId={caseId} answer={answer} />
            {failures.length > 0 && (
              <div className="answer-block">
                <label>工具失败</label>
                <ul className="tool-failures">
                  {failures.map((item, i) => (
                    <li key={i}>
                      <code>{item.tool_name || '未知工具'}</code> {item.error}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {answer.overrides?.length > 0 && (
              <details className="audit-history">
                <summary>人工判定历史（{answer.overrides.length}）</summary>
                {answer.overrides.map((item, i) => (
                  <article key={i}>
                    <Badge tone={VERDICTS[item.verdict]?.[1]}>{VERDICTS[item.verdict]?.[0]}</Badge>
                    <p>{item.reason}</p>
                    <small>
                      {item.actor} · {new Date(item.time * 1000).toLocaleString('zh-CN')}
                    </small>
                  </article>
                ))}
              </details>
            )}
            {canOverride ? (
              <div className="answer-block override-form">
                <label>人工改判</label>
                <div className="override-row">
                  <select aria-label="改判结论" value={verdict} onChange={(e) => setVerdict(e.target.value)}>
                    <option value="pass">通过</option>
                    <option value="partial">部分通过</option>
                    <option value="fail">未通过</option>
                  </select>
                  <input
                    aria-label="改判原因"
                    placeholder="改判原因（必填）"
                    maxLength={4000}
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                  />
                </div>
                <small className="muted">保留模型原判，并记录当前账号、原因与时间；改判后自动重新生成报告，优化建议需要手动重新生成。</small>
              </div>
            ) : (
              ACTIVE.has(run.status) && <Alert title="任务仍在运行">可以查看已生成的答案。人工改判在任务停止后开放。</Alert>
            )}
          </>
        )
      )}
    </Modal>
  );
}
