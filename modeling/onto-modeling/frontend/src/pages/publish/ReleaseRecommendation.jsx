import { useState } from 'react';
import { useApp } from '../../app/context.js';
import { errorText } from '../../api/errors.js';
import { Button } from '../../ui/index.jsx';

export default function ReleaseRecommendation({ projectId, releaseId }) {
  const { api } = useApp();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [stopping, setStopping] = useState(false);
  const [reason, setReason] = useState('');
  const act = async (stop) => {
    if (stop && !reason.trim()) { setMessage('请填写停止推荐原因'); return; }
    setBusy(true);
    try {
      if (stop) await api.stopDependencyRelease(projectId, releaseId, { reason });
      else await api.notifyDependencyRelease(projectId, releaseId);
      setMessage(stop ? '已停止推荐，已采用或正在更新的项目保持原状' : '已通知，直接下游可自主选择更新');
      setStopping(false);
    } catch (e) { setMessage(errorText(e)); }
    finally { setBusy(false); }
  };
  return (
    <div className="col g4">
      <div className="row g8">
        <Button size="xs" kind="ghost" disabled={busy} onClick={() => act(false)}>通知下游更新</Button>
        <Button size="xs" kind="ghost" disabled={busy} onClick={() => setStopping((v) => !v)}>停止推荐</Button>
      </div>
      {stopping ? <form onSubmit={(event) => { event.preventDefault(); act(true); }}>
        <label className="xs">停止推荐原因
          <input name="stop_reason" className="inp" value={reason} maxLength={2000} required onChange={(e) => setReason(e.target.value)} />
        </label>
        <button type="submit" disabled={busy}>确认停止推荐</button>
      </form> : null}
      <span role="status" className="xs muted">{message}</span>
    </div>
  );
}
