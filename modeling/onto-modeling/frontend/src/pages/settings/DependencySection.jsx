import { useEffect, useState } from 'react';
import { useApp, useProject } from '../../app/context.js';
import { errorText } from '../../api/errors.js';
import { Button } from '../../ui/index.jsx';

export function DependencySection({ archived }) {
  const { api } = useApp();
  const { pid } = useProject();
  const [data, setData] = useState(null);
  const [availability, setAvailability] = useState(null);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const refresh = async () => {
    const value = await api.dependencyStatus(pid);
    setData(value);
    const name = Object.keys(value.deps || {})[0];
    if (name) {
      try { setAvailability(await api.dependencyAvailability(pid, name)); } catch { setAvailability(null); }
    }
  };
  useEffect(() => { let live = true; api.dependencyStatus(pid).then((value) => { if (live) setData(value); }).catch(() => {}); return () => { live = false; }; }, [api, pid]);
  const name = Object.keys(data?.deps || {})[0];
  if (!name) return null;
  const act = async (action) => {
    setBusy(true);
    try { await action(); await refresh(); setMessage('操作已完成'); }
    catch (error) { setMessage(errorText(error)); }
    finally { setBusy(false); }
  };
  return <div className="card mt16">
    <div className="card-h"><h3>本体继承</h3></div>
    <div className="card-b">
      <p>当前公共版本：{data.deps[name].version}</p>
      {data.update ? <><p>正在更新到 {data.update.target.version}。插件不可用时也可在此取消。</p>
        <Button disabled={busy || archived} onClick={() => act(() => api.cancelDependencyUpdate(pid, { update_id: data.update.update_id }))}>取消本次更新</Button></> : null}
      <Button kind="ghost" disabled={busy} onClick={() => act(async () => {})}>检查来源状态</Button>
      {availability?.available === false && !data.update ? <>
        <p>公共来源已不可用。转为独立项目后保留当前本体，继承无法恢复。</p>
        <Button disabled={busy || archived} onClick={() => act(() => api.detachDependency(pid, name))}>转为独立项目</Button>
      </> : null}
      <p role="status">{message}</p>
    </div>
  </div>;
}
