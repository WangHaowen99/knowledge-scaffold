import React, { useEffect, useState } from 'react';
import { allPages, api } from './api.js';
import { FLAG_DESCRIPTIONS, resolvePackageLabel, resolveReleaseVersion } from './domain.js';
import { Alert, Badge, Button, Empty, Field, Heading, useAction } from './ui.jsx';

const PATTERN_STATUS = {
  proposed: ['待激活', 'amber'],
  active: ['已激活', 'green'],
  escalated: ['已升级', 'red'],
  paused: ['已暂停', 'neutral'],
  retired: ['已退役', 'neutral'],
};

const CANDIDATE_STATUS = {
  checking: ['检查中', 'blue'],
  gate_running: ['门槛验证中', 'blue'],
  test_running: ['测试验证中', 'blue'],
  waiting_auth: ['待授权恢复', 'amber'],
  awaiting_decision: ['待裁决', 'blue'],
  inconclusive: ['待人工评估', 'amber'],
  adopted: ['已采纳', 'green'],
  released: ['已正式发布', 'green'],
  not_adopted: ['未采纳', 'neutral'],
  gate_rejected: ['门槛未过', 'red'],
  test_failed: ['测试未过', 'red'],
  rejected_scope: ['越界被拒', 'red'],
  blocked_duplicate: ['重复拦截', 'red'],
  returned: ['门禁退回', 'red'],
  withdrawn: ['已撤回', 'neutral'],
};

const GATE_STATUS = {
  queued: ['排队中', 'neutral'],
  running: ['门禁对比中', 'blue'],
  bisect_needed: ['待二分定位', 'amber'],
  bisecting: ['二分定位中', 'amber'],
  ready: ['可放行', 'green'],
  released: ['已发布', 'green'],
  failed: ['未通过', 'red'],
};

const GATE_VERDICT = {
  pass: ['自动通过', 'green'],
  need_confirm: ['需人工确认', 'amber'],
  reject: ['统计退化', 'red'],
};

const RECOMMENDATION_LABEL = {
  adopt: ['建议采纳', 'green'],
  reject: ['建议拒绝', 'red'],
  inconclusive: ['需人工评估', 'amber'],
};

const TIER_VERDICT = {
  accepted: '通过',
  passed: '通过',
  rejected: '未通过',
  failed: '未通过',
  inconclusive: '不确定',
};

const LESSON_STATUS = {
  draft: ['草稿', 'amber'],
  reviewed: ['已发布', 'green'],
  published: ['已发布', 'green'],
  archived: ['已归档', 'neutral'],
};

const LESSON_OUTCOME = {
  adopted: ['采纳经验', 'green'],
  rejected: ['失败教训', 'red'],
  returned: ['退回教训', 'red'],
  rejected_scope: ['越界教训', 'amber'],
};

function tierText(tier) {
  if (!tier) return '—';
  const verdict = TIER_VERDICT[tier.verdict] || tier.verdict || '';
  const p = tier.target?.p != null ? `p=${tier.target.p.toFixed(4)}` : '';
  const cand = tier.target?.candidate ? `${tier.target.candidate[0]}/${tier.target.candidate[1]}` : '';
  return [verdict, cand, p].filter(Boolean).join(' · ') || '—';
}

export default function Patterns() {
  const [packages, setPackages] = useState([]);
  const [releases, setReleases] = useState([]);
  const [ontologyId, setOntologyId] = useState('');
  const [patterns, setPatterns] = useState(null);
  const [candidates, setCandidates] = useState([]);
  const [gates, setGates] = useState([]);
  const [pack, setPack] = useState(null);
  const [lessons, setLessons] = useState([]);
  const [selectedPatternId, setSelectedPatternId] = useState('');
  const [gateReason, setGateReason] = useState({});
  const [notice, setNotice] = useState('');
  const [pendingKey, setPendingKey] = useState('');
  const { busy, error, act } = useAction();

  async function runPending(key, fn) {
    setPendingKey(key);
    try {
      await act(fn);
    } finally {
      setPendingKey('');
    }
  }

  useEffect(() => {
    let live = true;
    allPages('/packages')
      .then((items) => {
        if (!live) return;
        setPackages(items);
        if (!ontologyId && items.length > 0) {
          const first = items[0].ontology_id;
          setOntologyId(first);
          load(first);
        }
      })
      .catch(() => {});
    return () => { live = false; };
  }, []);

  async function fetchAll(pkgId = ontologyId) {
    if (!pkgId.trim()) return;
    const q = encodeURIComponent(pkgId.trim());
    const [p, c, g, rels] = await Promise.all([
      api(`/patterns?ontology_id=${q}`),
      api(`/candidates?ontology_id=${q}`),
      api(`/release-gates?ontology_id=${q}`),
      allPages(`/packages/${q}/releases`).catch(() => []),
    ]);
    setPatterns(p.items || []);
    setCandidates(c.items || []);
    setGates(g.items || []);
    setReleases(rels || []);
    setPack(null);
    setLessons([]);
    setSelectedPatternId('');
  }

  async function load(pkgId = ontologyId) {
    if (!pkgId.trim()) return;
    await act(() => fetchAll(pkgId));
  }

  async function fetchPattern(pid) {
    const [pk, ls] = await Promise.all([
      api(`/patterns/${pid}/pack`),
      api(`/patterns/${pid}/lessons`),
    ]);
    setPack(pk);
    setLessons(ls.items || []);
    setSelectedPatternId(pid);
  }

  async function inspectPattern(pid) {
    await runPending(`pat:${pid}:inspect`, () => fetchPattern(pid));
  }

  async function decideGate(gid, decision) {
    const reason = (gateReason[gid] || '').trim() || `页面人工${decision}`;
    await runPending(`gate:${gid}:${decision}`, async () => {
      await api(`/release-gates/${gid}/decision`, {
        request_id: `rg_dec_${Date.now()}`,
        decision,
        reason,
      });
      await fetchAll();
    });
  }

  const patternNameById = Object.fromEntries((patterns || []).map((p) => [p.pattern_id, p.name]));
  const selectedPkgName = resolvePackageLabel(ontologyId, packages);
  const activePatternCount = (patterns || []).filter((p) => p.status === 'active').length;
  const openCandidateCount = candidates.filter((c) => !['adopted', 'released', 'not_adopted', 'gate_rejected', 'test_failed', 'rejected_scope', 'blocked_duplicate', 'returned', 'withdrawn'].includes(c.status)).length;
  const releasedGateCount = gates.filter((g) => g.status === 'released').length;

  return (
    <div className="panel-stack">
      <Heading title="失败模式、候选验证与发布门禁">
        以模式层组织反复出现的知识包缺陷，管理候选快照验证、经验库审核与发布门禁审批/人工放行。
      </Heading>
      {error && <Alert tone="red">{error}</Alert>}
      {notice && <Alert tone="blue">{notice}</Alert>}
      <div className="card toolbar-card">
        <Field label="选择知识包">
          <select
            value={ontologyId}
            disabled={busy}
            onChange={(e) => {
              const next = e.target.value;
              setOntologyId(next);
              if (next) load(next);
            }}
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
        <div className="row-actions">
          <Button variant="primary" busy={pendingKey === 'refresh'} disabled={busy || !ontologyId.trim()} onClick={() => runPending('refresh', () => fetchAll())}>
            刷新
          </Button>
          <Button busy={pendingKey === 'propose'} disabled={busy || !ontologyId.trim()} onClick={() => runPending('propose', async () => {
            setNotice('');
            const res = await api(`/patterns/propose?ontology_id=${encodeURIComponent(ontologyId.trim())}`, {});
            const createdCount = (res?.created || []).length;
            const updatedCount = (res?.updated || []).length;
            if (createdCount || updatedCount) {
              setNotice(`聚类完成：新增 ${createdCount} 个提议模式，合并补充 ${updatedCount} 个已有模式。`);
            } else {
              setNotice('当前没有满足聚类条件的新增未归属优化建议（仅基于普通数据评测或用户反馈产生的 A/B/C/F 类建议，且对应题目需在门禁集非留出区）。');
            }
            await fetchAll();
          })}>自动聚类提议模式</Button>
        </div>
      </div>

      {patterns && (
        <div className="metric-grid cols-4">
          <div className="metric-card tone-blue">
            <span className="metric-card-label">当前知识包</span>
            <strong className="metric-card-value compact" title={ontologyId}>{selectedPkgName}</strong>
          </div>
          <div className="metric-card tone-green">
            <div className="metric-card-head">
              <span className="metric-card-label">失败模式</span>
              <span className="metric-card-sub">活跃 {activePatternCount}</span>
            </div>
            <strong className="metric-card-value">{patterns.length}</strong>
          </div>
          <div className="metric-card tone-amber">
            <div className="metric-card-head">
              <span className="metric-card-label">候选验证</span>
              <span className="metric-card-sub">进行中 {openCandidateCount}</span>
            </div>
            <strong className="metric-card-value">{candidates.length}</strong>
          </div>
          <div className="metric-card tone-neutral">
            <div className="metric-card-head">
              <span className="metric-card-label">发布门禁</span>
              <span className="metric-card-sub">已发布 {releasedGateCount}</span>
            </div>
            <strong className="metric-card-value">{gates.length}</strong>
          </div>
        </div>
      )}

      {patterns && (
        <div className="card table-card">
          <div className="card-header">
            <h3>失败模式（{patterns.length}）</h3>
            <small>按 A/B/C/F 类别与落点聚类；激活后建模飞轮将自动拉取优化包</small>
          </div>
          {patterns.length === 0 ? (
            <Empty title="暂无失败模式">归因聚类后生成的模式会显示在这里。</Empty>
          ) : (
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>模式名称</th>
                    <th>类别</th>
                    <th>状态</th>
                    <th>题数（训练 / 门禁 / 测试）</th>
                    <th>连败</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {patterns.map((p) => {
                    const st = PATTERN_STATUS[p.status] || [p.status, 'neutral'];
                    return (
                      <tr key={p.pattern_id} className={selectedPatternId === p.pattern_id ? 'selected' : undefined}>
                        <td>
                          <strong className="package-name">{p.name}</strong>
                          {p.scope && <small>{p.scope}</small>}
                        </td>
                        <td>
                          <Badge tone={p.for_consumer ? 'amber' : 'blue'}>
                            {p.category}{p.for_consumer ? ' · 消费侧' : ''}
                          </Badge>
                        </td>
                        <td><Badge tone={st[1]}>{st[0]}</Badge></td>
                        <td>
                          <span className="split-chips">
                            <span className="split-chip">训练 <b>{p.counts.training}</b></span>
                            <span className="split-chip">门禁 <b>{p.counts.gate}</b></span>
                            <span className="split-chip">测试 <b>{p.counts.test}</b></span>
                          </span>
                        </td>
                        <td className="tabular">{p.rejected_streak > 0 ? <Badge tone="red">{p.rejected_streak}</Badge> : '0'}</td>
                        <td>
                          <div className="cell-actions">
                            {p.status !== 'active' && !p.for_consumer && (
                              <Button variant="primary" disabled={busy} onClick={() => act(async () => { await api(`/patterns/${p.pattern_id}/activate`, {}); await fetchAll(); })}>激活</Button>
                            )}
                            {p.status === 'active' && (
                              <Button disabled={busy} onClick={() => act(async () => { await api(`/patterns/${p.pattern_id}/pause`, {}); await fetchAll(); })}>暂停</Button>
                            )}
                            {!p.for_consumer && (
                              <Button
                                busy={pendingKey === `pat:${p.pattern_id}:inspect`}
                                disabled={busy}
                                onClick={() => inspectPattern(p.pattern_id)}
                              >优化包与经验</Button>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {pack && (
        <div className="card">
          <div className="card-header">
            <h3>
              模式优化包：{pack.pattern?.name || pack.name}
              <Badge tone="blue">rev {pack.pack_revision || 1}</Badge>
              <Badge tone="neutral">门禁 / 测试 / 留出已封存</Badge>
            </h3>
            <Button variant="text" onClick={() => { setPack(null); setLessons([]); setSelectedPatternId(''); }}>收起</Button>
          </div>
          <div className="split-chips">
            <span className="split-chip">训练题 <b>{(pack.training_cases || []).length}</b></span>
            <span className="split-chip">门禁题（封存） <b>{pack.sealed_counts?.gate ?? pack.counts?.gate ?? 0}</b></span>
            <span className="split-chip">测试题（封存） <b>{pack.sealed_counts?.test ?? pack.counts?.test ?? 0}</b></span>
            <span className="split-chip">留出题（封存） <b>{pack.sealed_counts?.holdout ?? pack.counts?.holdout ?? 0}</b></span>
          </div>
          {(pack.training_cases || []).length > 0 && (
            <ul className="pattern-pack-list">
              {(pack.training_cases || []).map((tc) => (
                <li key={tc.case_id}><code>{tc.case_id}</code>{tc.question}</li>
              ))}
            </ul>
          )}
          <h4>经验库审核（{lessons.length}）</h4>
          {lessons.length === 0 ? (
            <p className="muted">该模式暂无经验草稿。</p>
          ) : (
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr><th>经验 ID</th><th>结果</th><th>摘要</th><th>状态</th><th>审核</th></tr>
                </thead>
                <tbody>
                  {lessons.map((ls) => {
                    const lst = LESSON_STATUS[ls.status] || [ls.status, 'neutral'];
                    const outc = LESSON_OUTCOME[ls.outcome] || [ls.outcome, 'neutral'];
                    return (
                      <tr key={ls.lesson_id}>
                        <td><span className="code-pill">{ls.lesson_id}</span></td>
                        <td><Badge tone={outc[1]}>{outc[0]}</Badge></td>
                        <td>
                          {ls.summary}
                          {ls.rule_lesson && <small>规则经验：{ls.rule_lesson}</small>}
                        </td>
                        <td><Badge tone={lst[1]}>{lst[0]}</Badge></td>
                        <td>
                          {ls.status === 'draft' && (
                            <div className="cell-actions">
                              <Button variant="primary" disabled={busy} onClick={() => act(async () => {
                                await api(`/lessons/${ls.lesson_id}/review`, { action: 'review' });
                                await fetchPattern(selectedPatternId);
                              })}>审核发布</Button>
                              <Button disabled={busy} onClick={() => act(async () => {
                                await api(`/lessons/${ls.lesson_id}/review`, { action: 'archive' });
                                await fetchPattern(selectedPatternId);
                              })}>归档</Button>
                            </div>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {candidates.length > 0 && (
        <div className="card table-card">
          <div className="card-header">
            <h3>候选验证（{candidates.length}）</h3>
            <small>门槛组与测试组双层单侧 Fisher 检验结果</small>
          </div>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr><th>候选</th><th>失败模式</th><th>快照版本</th><th>门槛组</th><th>测试组</th><th>推荐</th><th>状态</th><th>裁决</th></tr>
              </thead>
              <tbody>
                {candidates.map((c) => {
                  const cid = c.candidate_id || c.id;
                  const patLabel = c.pattern_name || patternNameById[c.pattern_id] || c.pattern_id;
                  const snapVer = resolveReleaseVersion(c.candidate_ref || c.snapshot_ref || c.snapshot_release_id, releases);
                  const cst = CANDIDATE_STATUS[c.status] || [c.status, 'blue'];
                  const rec = c.recommendation ? (RECOMMENDATION_LABEL[c.recommendation] || [c.recommendation, 'neutral']) : null;
                  return (
                    <tr key={cid}>
                      <td><span className="code-pill">#{cid.slice(0, 8)}</span></td>
                      <td>
                        <strong className="package-name" title={c.pattern_id}>{patLabel}</strong>
                      </td>
                      <td><span className="version-tag" title={c.snapshot_release_id}>{snapVer}</span></td>
                      <td className="tabular">{tierText(c.gate)}</td>
                      <td className="tabular">{tierText(c.test)}</td>
                      <td>{rec ? <Badge tone={rec[1]}>{rec[0]}</Badge> : '—'}</td>
                      <td><Badge tone={cst[1]}>{cst[0]}</Badge></td>
                      <td>
                        <div className="cell-actions">
                          {c.status === 'waiting_auth' && (
                            <Button variant="primary" disabled={busy} onClick={() => act(async () => {
                              await api(`/candidates/${cid}/resume`, {});
                              await fetchAll();
                            })}>恢复测试层</Button>
                          )}
                          {['awaiting_decision', 'inconclusive', 'checking', 'waiting_auth'].includes(c.status) && (
                            <>
                              <Button
                                variant={c.status === 'waiting_auth' ? undefined : 'primary'}
                                busy={pendingKey === `cand:${cid}:adopt`}
                                disabled={busy}
                                onClick={() => runPending(`cand:${cid}:adopt`, async () => {
                                  await api(`/candidates/${cid}/decision`, { request_id: `cd_dec_${Date.now()}`, decision: 'adopt', reason: '页面采纳' });
                                  setNotice(`候选 #${cid.slice(0, 8)} 已采纳，经验草稿正在后台整理。`);
                                  await fetchAll();
                                })}
                              >{pendingKey === `cand:${cid}:adopt` ? '采纳中…' : '采纳'}</Button>
                              <Button
                                variant="danger"
                                busy={pendingKey === `cand:${cid}:reject`}
                                disabled={busy}
                                onClick={() => runPending(`cand:${cid}:reject`, async () => {
                                  await api(`/candidates/${cid}/decision`, { request_id: `cd_dec_${Date.now()}`, decision: 'reject', reason: '页面驳回' });
                                  setNotice(`候选 #${cid.slice(0, 8)} 已拒绝，经验草稿正在后台整理。`);
                                  await fetchAll();
                                })}
                              >{pendingKey === `cand:${cid}:reject` ? '处理中…' : '拒绝'}</Button>
                            </>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {gates.length > 0 && (
        <div className="card table-card">
          <div className="card-header">
            <h3>发布门禁（{gates.length}）</h3>
            <small>包级门禁对比结论、风险标记与正式版本绑定</small>
          </div>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr><th>门禁</th><th>候选数</th><th>统计 / 结论</th><th>风险标记</th><th>状态</th><th>正式版本</th><th>人工审批</th></tr>
              </thead>
              <tbody>
                {gates.map((g) => {
                  const gid = g.release_gate_id || g.id;
                  const gst = GATE_STATUS[g.status] || [g.status, 'amber'];
                  const gVerdict = g.verdict ? (GATE_VERDICT[g.verdict] || [g.verdict, 'neutral']) : null;
                  const formalVer = g.formal_release_id
                    ? resolveReleaseVersion(g.formal_release_receipt || g.formal_release_id, releases, g.formal_release_version || '')
                    : '';
                  return (
                    <tr key={gid}>
                      <td><span className="code-pill">#{gid.slice(0, 8)}</span></td>
                      <td className="tabular">{(g.candidate_ids || []).length} 个</td>
                      <td>
                        {gVerdict ? <Badge tone={gVerdict[1]}>{gVerdict[0]}</Badge> : (g.statistical || '—')}
                      </td>
                      <td>
                        {(g.flags || []).length > 0 ? (
                          <span className="compare-flags">
                            {g.flags.map((f) => (
                              <Badge key={f} tone="amber" title={FLAG_DESCRIPTIONS[f] || f}>{f}</Badge>
                            ))}
                          </span>
                        ) : '—'}
                      </td>
                      <td><Badge tone={gst[1]}>{gst[0]}</Badge></td>
                      <td>
                        {formalVer ? <span className="version-tag" title={g.formal_release_id}>{formalVer}</span> : '—'}
                      </td>
                      <td>
                        {g.status !== 'released' && (g.verdict === 'need_confirm' || g.verdict === 'reject') && (
                          <div className="cell-actions">
                            <input
                              value={gateReason[gid] || ''}
                              onChange={(e) => setGateReason((prev) => ({ ...prev, [gid]: e.target.value }))}
                              placeholder="审批/放行说明"
                              style={{ width: 140, minHeight: 32, padding: '4px 8px' }}
                            />
                            {g.verdict === 'need_confirm' && (
                              <>
                                <Button
                                  variant="primary"
                                  busy={pendingKey === `gate:${gid}:approve`}
                                  disabled={busy}
                                  onClick={() => decideGate(gid, 'approve')}
                                >批准</Button>
                                <Button
                                  variant="danger"
                                  busy={pendingKey === `gate:${gid}:reject`}
                                  disabled={busy}
                                  onClick={() => decideGate(gid, 'reject')}
                                >驳回</Button>
                              </>
                            )}
                            {g.verdict === 'reject' && (
                              <Button
                                variant="danger"
                                busy={pendingKey === `gate:${gid}:override`}
                                disabled={busy}
                                onClick={() => decideGate(gid, 'override')}
                              >人工放行</Button>
                            )}
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
