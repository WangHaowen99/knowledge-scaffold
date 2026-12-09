import { useState } from 'react';
import { useApp } from '../../app/context.js';
import { errorText } from '../../api/errors.js';
import { Button } from '../../ui/index.jsx';

export default function ReleaseRecommendation({ projectId, releaseId, recommendation, reason: stoppedReason = '', onChange }) {
  const { api } = useApp();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [stopping, setStopping] = useState(false);
  const [reason, setReason] = useState('');
  const act = async (stop) => {
    if (stop && !reason.trim()) { setMessage('请填写停止推荐原因'); return; }
    setBusy(true);
    try {
      const result = stop ? await api.stopDependencyRelease(projectId, releaseId, { reason })
        : await api.notifyDependencyRelease(projectId, releaseId);
      onChange(result);
      setMessage(stop ? '已停止推荐，已采用或正在更新的项目保持原状' : '已通知，直接下游可自主选择更新');
      setStopping(false);
    } catch (e) { setMessage(errorText(e)); }
    finally { setBusy(false); }
  };
  return (
    <div className="col g4">
      <div className="row g8">
        {recommendation === 'notified' ? <span className="xs muted">已通知下游</span>
          : <Button size="xs" kind="ghost" disabled={busy || !['unnotified', 'stopped'].includes(recommendation)} onClick={() => act(false)}>通知下游更新</Button>}
        {recommendation === 'notified' ? <Button size="xs" kind="ghost" disabled={busy} onClick={() => setStopping((v) => !v)}>停止推荐</Button> : null}
      </div>
      {recommendation === 'stopped' ? <span className="xs muted" title={stoppedReason}>已停止推荐{stoppedReason ? `：${stoppedReason}` : ''}</span> : null}
      {stopping && recommendation === 'notified' ? <form onSubmit={(event) => { event.preventDefault(); act(true); }}>
        <label className="xs">停止推荐原因
          <input name="stop_reason" className="inp" value={reason} maxLength={2000} required onChange={(e) => setReason(e.target.value)} />
        </label>
        <button type="submit" disabled={busy}>确认停止推荐</button>
      </form> : null}
      <span role="status" className="xs muted">{message}</span>
    </div>
  );
}
