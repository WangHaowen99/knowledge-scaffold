import React, { useEffect, useState } from 'react';
import { allPages, api } from './api.js';
import {
  COMPARISON_CLASS,
  COMPARISON_CLASS_ORDER,
  COMPARISON_PURPOSE,
  COMPARISON_STATUS,
  COMPARISON_VERDICT,
  FLAG_DESCRIPTIONS,
  buildComparisonPayload,
  comparisonHeadline,
  eligibleSourceRuns,
  resolvePackageLabel,
  resolveReleaseVersion,
  sourceRunLabel,
} from './domain.js';
import { Alert, Badge, Button, Empty, Field, Heading, Skeleton, useAction } from './ui.jsx';

export default function Compare({ id, sourceRunId = '', candidateReleaseId = '', navigate, runs = [], sets = [], sources = [] }) {
  const [packages, setPackages] = useState([]);
  const [releases, setReleases] = useState([]);
  const [detailReleases, setDetailReleases] = useState([]);
  const [packageRuns, setPackageRuns] = useState([]);
  const [workspaces, setWorkspaces] = useState([]);
  const [items, setItems] = useState(null);
  const [detail, setDetail] = useState(null);
  const [loadError, setLoadError] = useState('');
  const [notice, setNotice] = useState('');
  const [expanded, setExpanded] = useState({});
  const [form, setForm] = useState({
    source_run_id: sourceRunId || '',
    ontology_id: '',
    baseline_release_id: '',
    candidate_release_id: candidateReleaseId || '',
    eval_set_id: sets[0]?.id || '',
    data_source_id: '',
    workspace_id: '',
    purpose: 'explore',
  });
  const { busy, error, act } = useAction();

  useEffect(() => {
    let live = true;
    allPages('/packages')
      .then((pkgs) => {
        if (!live) return;
        setPackages(pkgs);
        setForm((prev) => (prev.ontology_id || !pkgs.length ? prev : { ...prev, ontology_id: pkgs[0].ontology_id }));
      })
      .catch(() => {});
    api('/workspaces')
      .then((result) => {
        if (!live) return;
        const list = result?.items || [];
        setWorkspaces(list);
        if (list.length) {
          setForm((prev) => (prev.workspace_id ? prev : { ...prev, workspace_id: list[0].id }));
        }
      })
      .catch(() => {});
    return () => { live = false; };
  }, []);

  useEffect(() => {
    if (!form.eval_set_id && sets.length) {
      setForm((prev) => (prev.eval_set_id ? prev : { ...prev, eval_set_id: sets[0].id }));
    }
  }, [sets, form.eval_set_id]);

  useEffect(() => {
    const pkgId = form.ontology_id.trim();
    if (!pkgId) {
      setReleases([]);
      setPackageRuns([]);
      return undefined;
    }
    let live = true;
    allPages(`/packages/${encodeURIComponent(pkgId)}/releases`)
      .then((list) => {
        if (!live) return;
        setReleases(list);
        if (list.length) {
          setForm((prev) => ({
            ...prev,
            baseline_release_id: prev.baseline_release_id || list[0].release_id,
            candidate_release_id: prev.candidate_release_id || list[0].release_id,
          }));
        }
      })
      .catch(() => { if (live) setReleases([]); });
    api(`/runs?ontology_id=${encodeURIComponent(pkgId)}&run_type=data&limit=20`)
      .then((page) => {
        if (live) setPackageRuns(page?.items || []);
      })
      .catch(() => { if (live) setPackageRuns([]); });
    return () => { live = false; };
  }, [form.ontology_id]);

  // Fetch releases for the detail comparison's package as fallback when baseline/candidate version is not yet on the record.
  useEffect(() => {
    const oid = detail?.ontology_id;
    if (!id || !oid) {
      setDetailReleases([]);
      return undefined;
    }
    if (detail?.baseline?.version && detail?.candidate?.version) {
      setDetailReleases([]);
      return undefined;
    }
    let live = true;
    allPages(`/packages/${encodeURIComponent(oid)}/releases`)
      .then((list) => { if (live) setDetailReleases(list || []); })
      .catch(() => { if (live) setDetailReleases([]); });
    return () => { live = false; };
  }, [id, detail?.ontology_id, detail?.baseline?.version, detail?.candidate?.version]);

  const sourceRunOptions = eligibleSourceRuns([...packageRuns, ...runs], form.ontology_id);
  const selectedSource = form.data_source_id ? sources.find((s) => s.id === form.data_source_id) : null;
  const needsWorkspace = !selectedSource || selectedSource.mode !== 'dataset';

  useEffect(() => {
    if (sourceRunId || candidateReleaseId) {
      const matched = runs.find((r) => r.id === sourceRunId);
      setForm((prev) => ({
        ...prev,
        source_run_id: sourceRunId || prev.source_run_id,
        ontology_id: matched?.base_ref?.ontology_id || matched?.package_ref?.ontology_id || prev.ontology_id,
        baseline_release_id: matched?.base_ref?.release_id || matched?.package_ref?.release_id || prev.baseline_release_id,
        candidate_release_id: candidateReleaseId || prev.candidate_release_id,
      }));
    }
  }, [sourceRunId, candidateReleaseId, runs]);

  async function loadList() {
    try {
      const data = await api('/comparisons?limit=50');
      setItems(data.items || []);
      setLoadError('');
    } catch (err) {
      setLoadError(err.message);
    }
  }

  async function loadDetail(cid) {
    try {
      const data = await api(`/comparisons/${cid}`);
      setDetail(data);
      setLoadError('');
    } catch (err) {
      setLoadError(err.message);
    }
  }

  useEffect(() => {
    if (id) {
      setExpanded({});
      loadDetail(id);
    } else {
      setDetail(null);
      loadList();
    }
  }, [id]);

  // E-06: auto-poll active comparisons every 4 seconds until terminal.
  useEffect(() => {
    if (!id || !detail || ['ready', 'failed', 'cancelled'].includes(detail.status)) return undefined;
    const timer = setInterval(() => {
      if (document.visibilityState === 'visible') loadDetail(id);
    }, 4000);
    return () => clearInterval(timer);
  }, [id, detail?.status]);

  async function toggleCaseDiff(idx) {
    if (expanded[idx]) {
      setExpanded((prev) => {
        const next = { ...prev };
        delete next[idx];
        return next;
      });
      return;
    }
    const baseRid = detail?.runs?.baseline;
    const candRid = detail?.runs?.candidate;
    setExpanded((prev) => ({ ...prev, [idx]: { loading: true } }));
    try {
      const [baseCase, candCase] = await Promise.all([
        baseRid ? api(`/runs/${baseRid}/results/${idx}/answer`).catch(() => null) : null,
        candRid ? api(`/runs/${candRid}/results/${idx}/answer`).catch(() => null) : null,
      ]);
      setExpanded((prev) => ({ ...prev, [idx]: { loading: false, baseline: baseCase, candidate: candCase } }));
    } catch (err) {
      setExpanded((prev) => ({ ...prev, [idx]: { loading: false, error: err.message } }));
    }
  }

  async function submitComparison(e) {
    e.preventDefault();
    await act(async () => {
      const body = buildComparisonPayload(form, sources);
      const created = await api('/comparisons', body);
      navigate(`/comparisons/${created.id}`);
    });
  }

  if (id) {
    if (!detail && !loadError) return <Skeleton />;
    const res = detail?.result;
    const verdictInfo = res?.verdict ? COMPARISON_VERDICT[res.verdict] : null;
    const statusInfo = detail?.status ? (COMPARISON_STATUS[detail.status] || [detail.status, 'blue']) : null;
    const pkgDisplay = detail ? resolvePackageLabel(detail.ontology_id, packages, detail.package_name) : '';
    const baseVersion = detail ? resolveReleaseVersion(detail.baseline, detailReleases) : '';
    const candVersion = detail ? resolveReleaseVersion(detail.candidate, detailReleases) : '';
    const purposeLabel = COMPARISON_PURPOSE[detail?.purpose] || detail?.purpose || '探索对比';
    const rawCounts = res?.counts || {};
    const orderedKeys = [
      ...COMPARISON_CLASS_ORDER.filter((k) => Object.prototype.hasOwnProperty.call(rawCounts, k)),
      ...Object.keys(rawCounts).filter((k) => !COMPARISON_CLASS_ORDER.includes(k)),
    ];
    const totalCasesCount = orderedKeys.reduce((acc, k) => acc + Number(rawCounts[k] || 0), 0);

    return (
      <div className="panel-stack">
        <Heading
          title={
            <>
              对比评测 #{id.slice(0, 8)}
              {statusInfo && <Badge tone={statusInfo[1]}>{statusInfo[0]}</Badge>}
              {verdictInfo && <Badge tone={verdictInfo[1]}>{verdictInfo[0]}</Badge>}
            </>
          }
          actions={
            <>
              <Button onClick={() => navigate('/compare')}>返回列表</Button>
              {detail && !['ready', 'failed', 'cancelled'].includes(detail.status) && (
                <>
                  <Button variant="primary" disabled={busy} onClick={() => act(async () => {
                    const updated = await api(`/comparisons/${id}/resume`, {});
                    if (updated) setDetail(updated);
                    setNotice('已触发恢复继续，后台正在处理未完成用例（页面每 4 秒自动刷新）');
                  })}>
                    恢复继续
                  </Button>
                  <Button variant="danger" disabled={busy} onClick={() => act(async () => {
                    const updated = await api(`/comparisons/${id}/cancel`, {});
                    if (updated) setDetail(updated);
                    setNotice('已请求停止本次对比评测');
                  })}>
                    停止对比
                  </Button>
                </>
              )}
            </>
          }
        >
          {detail && (
            <span className="compare-meta-bar">
              <strong className="package-name" title={detail.ontology_id}>{pkgDisplay}</strong>
              <span className="compare-meta-sep" aria-hidden="true">·</span>
              <span className="compare-vs">
                基线 <span className="version-tag" title={detail.baseline?.release_id}>{baseVersion}</span>
                <span>vs</span>
                候选 <span className="version-tag" title={detail.candidate?.release_id}>{candVersion}</span>
              </span>
              <span className="compare-meta-sep" aria-hidden="true">·</span>
              <Badge tone="blue">{purposeLabel}</Badge>
            </span>
          )}
        </Heading>
        {(loadError || error) && <Alert tone="red">{loadError || error}</Alert>}
        {detail?.status === 'failed' && detail?.error?.message && (
          <Alert tone="red" title={`对比执行失败（${detail.error.code || 'failed'}）`}>
            {detail.error.message}
          </Alert>
        )}
        {notice && <Alert tone="green">{notice}</Alert>}
        {res && (
          <>
            <Alert tone={res.comparable?.ok ? 'blue' : 'red'} title={comparisonHeadline(detail)}>
              <div className="compare-summary-lines">
                {res.note && <div>{res.note}</div>}
                <div>
                  可比性：{res.comparable?.ok ? '配置一致（可比）' : `不可比（${(res.comparable?.reasons || []).join('、')}）`}
                  {' · '}执行方式：{detail?.interleaved ? '交替执行' : '先后执行'}
                </div>
                {(res.flags || []).length > 0 && (
                  <div className="compare-flags">
                    <span>风险标记：</span>
                    {res.flags.map((f) => (
                      <Badge key={f} tone="amber" title={FLAG_DESCRIPTIONS[f] || f}>{f}</Badge>
                    ))}
                  </div>
                )}
                {res.stage === 'p1' && (res.ci95 || res.ci_low != null) && (
                  <div>
                    平均变化 Δ = {((res.delta || 0) * 100).toFixed(2)}pp · 95% CI [{(((res.ci95?.[0] ?? res.ci_low) || 0) * 100).toFixed(2)}pp, {(((res.ci95?.[1] ?? res.ci_high) || 0) * 100).toFixed(2)}pp]
                    {res.ci_halfwidth != null ? `（半宽 ±${(res.ci_halfwidth * 100).toFixed(2)}pp）` : ''}
                    {' · '}有效用例 {res.valid_cases}
                  </div>
                )}
                {res.sign_test_p != null && <div>符号检验 p = {res.sign_test_p.toFixed(4)}</div>}
              </div>
            </Alert>
            <div className="card">
              <div className="card-header">
                <h3>用例结果分布</h3>
                <small>共 {totalCasesCount} 道用例</small>
              </div>
              <div className="metric-grid cols-6">
                {orderedKeys.map((cls) => {
                  const count = Number(rawCounts[cls] || 0);
                  const [label, tone] = COMPARISON_CLASS[cls] || [cls, 'neutral'];
                  const pct = totalCasesCount > 0 ? `${Math.round((count / totalCasesCount) * 100)}%` : '0%';
                  return (
                    <div key={cls} className={`metric-card tone-${tone}`}>
                      <div className="metric-card-head">
                        <Badge tone={tone}>{label}</Badge>
                        <span className="metric-card-sub">{pct}</span>
                      </div>
                      <strong className="metric-card-value">{count}</strong>
                    </div>
                  );
                })}
              </div>
            </div>
            <div className="card table-card">
              <div className="card-header">
                <h3>逐题对比明细（{(res.cases || []).length}）</h3>
              </div>
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>问题</th>
                      <th>基线</th>
                      <th>候选</th>
                      <th>归类</th>
                      <th>明细</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(res.cases || []).map((c) => {
                      const diff = expanded[c.index];
                      return (
                        <React.Fragment key={`${c.index}-${c.case_id || ''}`}>
                          <tr>
                            <td className="tabular">{c.index + 1}</td>
                            <td>{c.question}</td>
                            <td className="tabular">{c.baseline_tally ? `${c.baseline_tally.pass}/${c.baseline_tally.valid}` : c.baseline}</td>
                            <td className="tabular">{c.candidate_tally ? `${c.candidate_tally.pass}/${c.candidate_tally.valid}` : c.candidate}</td>
                            <td>
                              <Badge tone={COMPARISON_CLASS[c.class]?.[1] || 'neutral'}>
                                {COMPARISON_CLASS[c.class]?.[0] || c.class}
                              </Badge>
                            </td>
                            <td>
                              <Button variant="text" onClick={() => toggleCaseDiff(c.index)}>
                                {diff ? '收起' : '并排对比'}
                              </Button>
                            </td>
                          </tr>
                          {diff && (
                            <tr>
                              <td colSpan={6}>
                                {diff.loading ? (
                                  <Skeleton />
                                ) : diff.error ? (
                                  <Alert tone="red">{diff.error}</Alert>
                                ) : (
                                  <div className="compare-diff-grid">
                                    <div className="compare-diff-box">
                                      <strong>基线回答（{baseVersion}）</strong>
                                      <p>{diff.baseline?.answer || '（无回答或已封存）'}</p>
                                      <small>判分理由：{(diff.baseline?.override || diff.baseline?.judgement)?.reason || '—'}</small>
                                    </div>
                                    <div className="compare-diff-box">
                                      <strong>候选回答（{candVersion}）</strong>
                                      <p>{diff.candidate?.answer || '（无回答或已封存）'}</p>
                                      <small>判分理由：{(diff.candidate?.override || diff.candidate?.judgement)?.reason || '—'}</small>
                                    </div>
                                  </div>
                                )}
                              </td>
                            </tr>
                          )}
                        </React.Fragment>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          </>
        )}
      </div>
    );
  }

  return (
    <div className="panel-stack">
      <Heading title="对比评测">
        在同一份用例、数据源与模型配置下对比基线与候选版本，支持 P0&apos; 快速对照与阶段 1 门禁统计判定（含 A/A 标定）。
      </Heading>
      {(loadError || error) && <Alert tone="red">{loadError || error}</Alert>}
      <form className="card" onSubmit={submitComparison}>
        <div className="card-header">
          <h3>发起新对比评测</h3>
        </div>
        <div className="compare-form-grid">
          <Field label="选择知识包">
            <select
              value={form.ontology_id}
              onChange={(e) => setForm({
                ...form,
                ontology_id: e.target.value,
                baseline_release_id: '',
                candidate_release_id: '',
                source_run_id: '',
              })}
              required
            >
              {packages.length === 0 ? (
                <option value="">暂无可用知识包</option>
              ) : (
                packages.map((p) => (
                  <option key={p.ontology_id} value={p.ontology_id}>
                    {p.name || p.ontology_id}（{p.ontology_id}）
                  </option>
                ))
              )}
            </select>
          </Field>
          <Field label="用途">
            <select value={form.purpose} onChange={(e) => setForm({ ...form, purpose: e.target.value })}>
              <option value="explore">探索对比（P0&apos; 分歧重问）</option>
              <option value="gate">门禁对比（阶段 1 K=3 + 95% CI）</option>
              <option value="aa">A/A 噪声标定（K=3）</option>
            </select>
          </Field>
          <Field label="基线版本">
            {releases.length > 0 ? (
              <select
                value={form.baseline_release_id}
                onChange={(e) => setForm({ ...form, baseline_release_id: e.target.value })}
                required
              >
                {releases.map((r) => (
                  <option key={r.release_id} value={r.release_id}>
                    {r.version || r.release_id}（{r.kind === 'evaluation_snapshot' ? '快照' : '正式'} · {r.release_id.slice(0, 8)}）
                  </option>
                ))}
              </select>
            ) : (
              <input value={form.baseline_release_id} onChange={(e) => setForm({ ...form, baseline_release_id: e.target.value })} required />
            )}
          </Field>
          <Field label="候选版本（A/A 标定时选相同版本）">
            {releases.length > 0 ? (
              <select
                value={form.candidate_release_id}
                onChange={(e) => setForm({ ...form, candidate_release_id: e.target.value })}
                required
              >
                {releases.map((r) => (
                  <option key={r.release_id} value={r.release_id}>
                    {r.version || r.release_id}（{r.kind === 'evaluation_snapshot' ? '快照' : '正式'} · {r.release_id.slice(0, 8)}）
                  </option>
                ))}
              </select>
            ) : (
              <input value={form.candidate_release_id} onChange={(e) => setForm({ ...form, candidate_release_id: e.target.value })} required />
            )}
          </Field>
          <div className="field-full">
            <Field label="参照轮次（可选，选中后自动复用其评测集、数据源与工作空间）">
              <select value={form.source_run_id} onChange={(e) => setForm({ ...form, source_run_id: e.target.value })}>
                <option value="">不指定参照轮次（手动选择下方评测集与工作空间）</option>
                {form.source_run_id && !sourceRunOptions.some((r) => r.id === form.source_run_id) && (
                  <option value={form.source_run_id}>#{form.source_run_id.slice(0, 8)}（当前指定）</option>
                )}
                {sourceRunOptions.map((r) => (
                  <option key={r.id} value={r.id}>
                    {sourceRunLabel(r)}
                  </option>
                ))}
              </select>
            </Field>
          </div>
          {!form.source_run_id && (
            <>
              <Field label="评测集">
                <select value={form.eval_set_id} onChange={(e) => setForm({ ...form, eval_set_id: e.target.value })} required>
                  {sets.length === 0 ? (
                    <option value="">暂无可用评测集</option>
                  ) : (
                    sets.map((s) => (
                      <option key={s.id} value={s.id}>{s.name}</option>
                    ))
                  )}
                </select>
              </Field>
              <Field label="数据源">
                <select value={form.data_source_id} onChange={(e) => setForm({ ...form, data_source_id: e.target.value })}>
                  <option value="">无数据源（none）</option>
                  {sources.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name}（{s.mode === 'dataset' ? '上传数据' : s.mode === 'connection' ? '外部连接' : s.mode}）
                    </option>
                  ))}
                </select>
              </Field>
              {needsWorkspace && (
                <div className="field-full">
                  <Field label="执行工作空间">
                    {workspaces.length > 0 ? (
                      <select
                        value={form.workspace_id}
                        onChange={(e) => setForm({ ...form, workspace_id: e.target.value })}
                        required
                      >
                        <option value="">请选择执行工作空间</option>
                        {workspaces.map((w) => (
                          <option key={w.id} value={w.id}>
                            {w.name ? `${w.name}（${w.id}）` : w.id}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <input
                        value={form.workspace_id}
                        onChange={(e) => setForm({ ...form, workspace_id: e.target.value })}
                        placeholder="请输入工作空间 ID（如 e2e-test1）"
                        required
                      />
                    )}
                  </Field>
                </div>
              )}
            </>
          )}
        </div>
        <div className="row-actions">
          <Button type="submit" variant="primary" disabled={busy}>发起对比评测</Button>
        </div>
      </form>
      <div className="card table-card">
        <div className="card-header">
          <h3>历史对比评测任务{items ? `（${items.length}）` : ''}</h3>
        </div>
        {items === null ? (
          <Skeleton />
        ) : items.length === 0 ? (
          <Empty title="暂无对比评测">在上方填写基线与候选版本，或从已完成的评测详情点击“对比评测”。</Empty>
        ) : (
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>编号</th>
                  <th>知识包</th>
                  <th>版本对比</th>
                  <th>用途</th>
                  <th>状态</th>
                  <th>结论</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => {
                  const pkgName = resolvePackageLabel(item.ontology_id, packages, item.package_name);
                  const st = COMPARISON_STATUS[item.status] || [item.status, 'blue'];
                  const bVer = item.baseline?.version;
                  const cVer = item.candidate?.version;
                  return (
                    <tr key={item.id}>
                      <td><span className="code-pill">#{item.id.slice(0, 8)}</span></td>
                      <td>
                        <span className="package-name" title={item.ontology_id}>{pkgName}</span>
                      </td>
                      <td>
                        {bVer || cVer ? (
                          <span className="compare-vs">
                            <span className="version-tag">{bVer || `#${String(item.baseline?.release_id || '').slice(0, 8)}`}</span>
                            <span>→</span>
                            <span className="version-tag">{cVer || `#${String(item.candidate?.release_id || '').slice(0, 8)}`}</span>
                          </span>
                        ) : '—'}
                      </td>
                      <td>{COMPARISON_PURPOSE[item.purpose] || item.purpose || '探索对比'}</td>
                      <td><Badge tone={st[1]}>{st[0]}</Badge></td>
                      <td>{comparisonHeadline(item)}</td>
                      <td><Button onClick={() => navigate(`/comparisons/${item.id}`)}>查看详情</Button></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
