import React, { useEffect, useState } from 'react';
import { allPages, api } from './api.js';
import {
  GATE_SPLIT_TONES,
  formatGateSetTitle,
  gateSplitLabel,
} from './domain.js';
import { Alert, Badge, Button, Empty, Field, Heading, useAction } from './ui.jsx';

const SPLITS = ['holdout', 'regression', 'capability', 'candidate'];
const FEEDBACK_CANDIDATE_STATUS = {
  pending: ['待审核', 'amber'],
  approved: ['已入集', 'green'],
  rejected: ['已驳回', 'red'],
};

function formatTime(ts) {
  if (!ts) return '尚未运行';
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false });
}

export default function GateSet({ sets = [] }) {
  const [packages, setPackages] = useState([]);
  const [ontologyId, setOntologyId] = useState('');
  const [importSetId, setImportSetId] = useState(sets[0]?.id || '');
  const [gateSet, setGateSet] = useState(null);
  const [aaInfo, setAaInfo] = useState(null);
  const [candidates, setCandidates] = useState([]);
  const [editingCases, setEditingCases] = useState([]);
  const [newQ, setNewQ] = useState('');
  const [newRef, setNewRef] = useState('');
  const [newSplit, setNewSplit] = useState('regression');
  const [message, setMessage] = useState('');
  const { busy, error, act } = useAction();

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

  useEffect(() => {
    if (!importSetId && sets.length > 0) setImportSetId(sets[0].id);
  }, [sets]);

  async function fetchAll(pkgId = ontologyId, { clearMsg = false } = {}) {
    if (!pkgId.trim()) return;
    const encoded = encodeURIComponent(pkgId.trim());
    const [gs, cand, aa] = await Promise.all([
      api(`/packages/${encoded}/gate-set`),
      api(`/packages/${encoded}/gate-candidates`),
      api(`/packages/${encoded}/aa-results`).catch(() => null),
    ]);
    setGateSet(gs);
    setEditingCases(gs.cases || []);
    setCandidates(cand.items || []);
    setAaInfo(aa);
    if (clearMsg) setMessage('');
  }

  async function load(pkgId = ontologyId) {
    if (!pkgId.trim()) return;
    await act(() => fetchAll(pkgId, { clearMsg: true }));
  }

  async function saveCases(nextCases, msg = '门禁评测集已保存') {
    const encoded = encodeURIComponent(ontologyId.trim());
    const pkg = packages.find((p) => p.ontology_id === ontologyId.trim());
    await act(async () => {
      await api(`/packages/${encoded}/gate-set`, {
        name: formatGateSetTitle(gateSet, pkg?.name || ''),
        cases: nextCases,
      }, 'PUT');
      await fetchAll();
      setMessage(msg);
    });
  }

  async function importFromEvalSet() {
    if (!ontologyId.trim() || !importSetId) return;
    const encoded = encodeURIComponent(ontologyId.trim());
    const pkg = packages.find((p) => p.ontology_id === ontologyId.trim());
    await act(async () => {
      const src = await api(`/eval-sets/${encodeURIComponent(importSetId)}`);
      const existingByQ = new Set(
        editingCases.map((c) => String(c.question || '').trim().toLowerCase()).filter(Boolean),
      );
      const imported = [];
      for (const c of src.cases || []) {
        const q = String(c.question || '').trim();
        if (!q || existingByQ.has(q.toLowerCase())) continue;
        existingByQ.add(q.toLowerCase());
        const item = { question: q, reference: c.reference || '' };
        if (c.case_id) item.case_id = c.case_id;
        if (c.tags) item.tags = c.tags;
        if (c.expect) item.expect = c.expect;
        if (c.critical != null) item.critical = !!c.critical;
        imported.push(item);
      }
      if (!imported.length) {
        setMessage('所选评测集中的用例已全部存在于当前门禁集，无需重复导入');
        return;
      }
      const next = [...editingCases, ...imported];
      await api(`/packages/${encoded}/gate-set`, {
        name: formatGateSetTitle(gateSet, pkg?.name || ''),
        cases: next,
      }, 'PUT');
      await fetchAll();
      setMessage(`已从「${src.name || importSetId}」导入 ${imported.length} 道用例（系统已按默认规则自动分配留出题/回归题/能力题分区）`);
    });
  }

  const canEdit = Boolean(gateSet && (gateSet.is_steward || !gateSet.exists));
  const selectedPkg = packages.find((p) => p.ontology_id === ontologyId);
  const latestAa = aaInfo?.latest;
  const displayTitle = gateSet ? formatGateSetTitle(gateSet, selectedPkg?.name || '') : '';
  const totalGateCases = SPLITS.reduce((sum, s) => sum + Number(gateSet?.counts?.[s] || 0), 0);
  const holdoutUses = gateSet?.holdout_uses ?? 0;

  return (
    <div className="panel-stack">
      <Heading title="包级门禁评测集与反馈候选题">
        管理知识包的四分区门禁集（留出题 / 回归题 / 能力题 / 候选题），留出题对非评测负责人严格封存；支持从已有评测集一键导入、A/A 噪声标定监控与审核用户反馈转入能力分区。
      </Heading>
      {error && <Alert tone="red">{error}</Alert>}
      {message && <Alert tone="green">{message}</Alert>}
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
          <Button variant="primary" disabled={busy || !ontologyId.trim()} onClick={() => load()}>刷新门禁集</Button>
        </div>
      </div>
      {gateSet && (
        <div className="card">
          <div className="card-header">
            <h3 title={gateSet.ontology_id}>
              {displayTitle}
              {!gateSet.exists && <Badge tone="neutral">尚未创建</Badge>}
              {gateSet.f4_unconfirmed_delete && <Badge tone="amber">F4 待复核删除</Badge>}
              {aaInfo?.gate_paused && <Badge tone="red">A/A 异常：门禁已暂停</Badge>}
              {gateSet.exists && !gateSet.is_steward && <Badge tone="neutral">非负责人（留出题已封存）</Badge>}
            </h3>
            {gateSet.is_steward && gateSet.exists && (
              <div className="row-actions">
                <Button disabled={busy} onClick={() => act(async () => {
                  const res = await api(`/packages/${encodeURIComponent(ontologyId.trim())}/gate-set/rotate-holdout?force=true`, {});
                  await fetchAll();
                  setMessage(`已轮换留出题 ${res.rotated?.length || 0} 道`);
                })}>轮换留出题</Button>
                {gateSet.f4_unconfirmed_delete && (
                  <Button disabled={busy} onClick={() => act(async () => {
                    await api(`/packages/${encodeURIComponent(ontologyId.trim())}/gate-set/confirm-deletes`, { confirmed: true });
                    await fetchAll();
                    setMessage('已确认删除记录');
                  })}>确认删除记录</Button>
                )}
              </div>
            )}
          </div>
          <div className="metric-section">
            <div className="metric-section-label">四分区题量分布（共 {totalGateCases} 题）</div>
            <div className="metric-grid cols-4">
              {SPLITS.map((split) => {
                const count = Number(gateSet.counts?.[split] || 0);
                const tone = GATE_SPLIT_TONES[split] || 'neutral';
                const pct = totalGateCases > 0 ? `${Math.round((count / totalGateCases) * 100)}%` : '0%';
                return (
                  <div key={split} className={`metric-card tone-${tone}`}>
                    <div className="metric-card-head">
                      <Badge tone={tone}>{gateSplitLabel(split)}</Badge>
                      <span className="metric-card-sub">{pct}</span>
                    </div>
                    <strong className="metric-card-value">{count}</strong>
                  </div>
                );
              })}
            </div>
          </div>
          <div className="metric-section">
            <div className="metric-section-label">留出集健康度与 A/A 噪声标定</div>
            <div className="metric-grid cols-4">
              <div className={`metric-card ${holdoutUses >= 8 ? 'tone-amber' : 'tone-neutral'}`}>
                <span className="metric-card-label">留出集使用次数</span>
                <strong className="metric-card-value">{holdoutUses} / 10</strong>
              </div>
              <div className="metric-card tone-neutral">
                <span className="metric-card-label">上次 A/A 标定</span>
                <strong className="metric-card-value compact">{formatTime(latestAa?.created_at)}</strong>
              </div>
              <div className="metric-card tone-blue">
                <span className="metric-card-label">A/A 噪声额度</span>
                <strong className="metric-card-value">{latestAa?.noise_allowance ?? '—'}</strong>
              </div>
              <div className={`metric-card ${latestAa?.unstable_rate > 0.1 ? 'tone-amber' : 'tone-green'}`}>
                <span className="metric-card-label">不稳定题比例</span>
                <strong className="metric-card-value">
                  {latestAa?.unstable_rate != null ? `${(latestAa.unstable_rate * 100).toFixed(1)}%` : '—'}
                </strong>
              </div>
            </div>
          </div>
        </div>
      )}
      {gateSet && (
        <div className="card table-card">
          <div className="card-header">
            <h3>门禁集用例列表（{editingCases.length} 条{canEdit ? '，含留出题' : '，留出题已隐藏'}）</h3>
          </div>
          {canEdit && (
            <div className="card-toolbar">
              <div className="panel-stack" style={{ gap: 10 }}>
                {sets.length > 0 && (
                  <div className="gate-inline-form">
                    <select
                      aria-label="选择要导入的评测集"
                      value={importSetId}
                      disabled={busy}
                      onChange={(e) => setImportSetId(e.target.value)}
                      style={{ flex: '1 1 280px' }}
                    >
                      {sets.map((s) => (
                        <option key={s.id} value={s.id}>
                          {s.name}（{s.case_count ?? 0} 题）
                        </option>
                      ))}
                    </select>
                    <Button variant="primary" disabled={busy || !importSetId} onClick={importFromEvalSet}>
                      从评测集导入
                    </Button>
                  </div>
                )}
                <div className="gate-inline-form">
                  <input value={newQ} onChange={(e) => setNewQ(e.target.value)} placeholder="新增问题" />
                  <input value={newRef} onChange={(e) => setNewRef(e.target.value)} placeholder="参考答案" />
                  <select value={newSplit} onChange={(e) => setNewSplit(e.target.value)}>
                    {SPLITS.map((s) => <option key={s} value={s}>{gateSplitLabel(s)}</option>)}
                  </select>
                  <Button variant="primary" disabled={busy || !newQ.trim()} onClick={() => {
                    const next = [...editingCases, { question: newQ.trim(), reference: newRef.trim(), split: newSplit }];
                    setNewQ('');
                    setNewRef('');
                    saveCases(next, '已新增门禁集用例');
                  }}>新增用例</Button>
                </div>
              </div>
            </div>
          )}
          {editingCases.length === 0 ? (
            <Empty title="门禁集暂无可见用例">{canEdit ? '可从上方下拉选择已有评测集一键导入，或手动新增用例并指定分区。' : '当前仅展示非留出题。'}</Empty>
          ) : (
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>用例 ID</th>
                    <th>问题</th>
                    <th>分区</th>
                    <th>关键题</th>
                    {gateSet.is_steward && <th>操作</th>}
                  </tr>
                </thead>
                <tbody>
                  {editingCases.map((c, idx) => (
                    <tr key={c.case_id || idx}>
                      <td><span className="code-pill">{c.case_id || idx + 1}</span></td>
                      <td>{c.question}</td>
                      <td>
                        {gateSet.is_steward ? (
                          <select
                            value={c.split || 'regression'}
                            disabled={busy}
                            onChange={(e) => {
                              const next = editingCases.map((item, j) => (j === idx ? { ...item, split: e.target.value } : item));
                              setEditingCases(next);
                              saveCases(next, '已更新用例分区');
                            }}
                          >
                            {SPLITS.map((s) => <option key={s} value={s}>{gateSplitLabel(s)}</option>)}
                          </select>
                        ) : (
                          <Badge tone={GATE_SPLIT_TONES[c.split] || 'neutral'}>{gateSplitLabel(c.split)}</Badge>
                        )}
                      </td>
                      <td>
                        {gateSet.is_steward ? (
                          <input
                            type="checkbox"
                            checked={!!c.critical}
                            disabled={busy}
                            onChange={(e) => {
                              const next = editingCases.map((item, j) => (j === idx ? { ...item, critical: e.target.checked } : item));
                              setEditingCases(next);
                              saveCases(next, '已更新关键题标记');
                            }}
                          />
                        ) : (
                          c.critical ? <Badge tone="amber">关键</Badge> : '—'
                        )}
                      </td>
                      {gateSet.is_steward && (
                        <td>
                          <Button
                            variant="danger"
                            disabled={busy}
                            onClick={() => {
                              const next = editingCases.filter((_, j) => j !== idx);
                              setEditingCases(next);
                              saveCases(next, '已删除门禁集用例');
                            }}
                          >
                            删除
                          </Button>
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
      {gateSet && (
        <div className="card table-card">
          <div className="card-header">
            <h3>用户反馈候选题（入能力分区，绝不进留出题）</h3>
          </div>
          {candidates.length === 0 ? (
            <Empty title="暂无待审核候选题">从已确认的消费反馈轮次可一键转入候选题池。</Empty>
          ) : (
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>问题</th>
                    <th>来源版本</th>
                    <th>状态</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {candidates.map((c) => {
                    const st = FEEDBACK_CANDIDATE_STATUS[c.status] || [c.status, 'neutral'];
                    return (
                      <tr key={c.id}>
                        <td>{c.question}</td>
                        <td>{c.source_version ? <span className="version-tag">{c.source_version}</span> : '—'}</td>
                        <td><Badge tone={st[1]}>{st[0]}</Badge></td>
                        <td>
                          {c.status === 'pending' && (
                            <div className="cell-actions">
                              <Button variant="primary" disabled={busy} onClick={() => act(async () => {
                                await api(`/packages/${encodeURIComponent(ontologyId.trim())}/gate-candidates/${c.id}/review`, { action: 'approve' });
                                await fetchAll();
                                setMessage('已通过审核并加入能力题分区');
                              })}>通过入集</Button>
                              <Button disabled={busy} onClick={() => act(async () => {
                                await api(`/packages/${encodeURIComponent(ontologyId.trim())}/gate-candidates/${c.id}/review`, { action: 'reject' });
                                await fetchAll();
                                setMessage('已驳回该候选题');
                              })}>驳回</Button>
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
    </div>
  );
}
