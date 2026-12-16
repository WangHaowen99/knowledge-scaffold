import { useEffect, useState } from 'react';
import { useApp } from '../../app/context.js';
import { errorText } from '../../api/errors.js';
import { Button, Card, Modal, Note } from '../../ui/index.jsx';

export default function PrivatePackCleanup({ tick, onChanged, administrator = false }) {
  const { api } = useApp();
  const [items, setItems] = useState([]);
  const [target, setTarget] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let alive = true;
    const load = administrator ? api.adminPrivatePacks : api.myPrivatePacks;
    load().then((data) => { if (alive) setItems(data.items || []); })
      .catch((failure) => { if (alive) setError(errorText(failure)); });
    return () => { alive = false; };
  }, [api, tick, administrator]);
  const remove = async () => {
    setBusy(true);
    setError('');
    try {
      const cleanup = administrator ? api.removeAdminPrivatePack : api.removeMyPrivatePack;
      await cleanup(target.name, target.revision);
      setTarget(null);
      await onChanged();
    } catch (failure) {
      setError(errorText(failure));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Card title={administrator ? '管理用户私有包' : '已安装的私有包'}>
      <div className="muted sm">清理未引用的包可释放版本额度和名称。已使用过的项目历史也算引用。</div>
      {items.map((item) => (
        <div className="row mt8" key={item.name}>
          <span>{item.name} · {item.versions.length} 个版本
            {administrator ? <span className="muted sm"> · 所有者：{item.owner}</span> : null}
          </span><span className="sp" />
          <Button size="sm" disabled={busy} onClick={() => { setError(''); setTarget(item); }}>清理</Button>
        </div>
      ))}
      {!items.length ? <div className="muted sm mt8">暂无私有包</div> : null}
      {error ? <Note tone="red" className="mt8">{error}</Note> : null}
      <Modal open={!!target} title={target ? `清理 ${target.name}？` : ''} onClose={() => !busy && setTarget(null)}
        foot={<><Button disabled={busy} onClick={() => setTarget(null)}>取消</Button>
          <Button disabled={busy} onClick={remove}>确认清理</Button></>}>
        <Note tone="amber">将归档此包全部私有版本并释放名称；不删除项目产物。若仍有项目或历史引用，清理会被拒绝。</Note>
        {target ? <div className="sm mt8">所有者：{target.owner}；版本：{target.versions.join('、')}</div> : null}
        {error ? <Note tone="red" className="mt8">{error}</Note> : null}
      </Modal>
    </Card>
  );
}
