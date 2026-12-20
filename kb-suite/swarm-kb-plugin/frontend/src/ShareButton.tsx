import { Plus, RefreshCw, Share2, Users } from 'lucide-react';
import { useEffect, useState } from 'react';
import { useKbScope } from './backend';
import { libraryConfigSchema } from './permissions';
import { rpc } from './rpc';
import {
  actionText, ownerShares, shareCandidates, shareRestriction, subjectLabel, subjects,
  type Assignment, type ShareInfo, type Subject, type SubjectType,
} from './sharing';
import { errorText, useToast } from './toast';
import type { KnowledgeBase } from './types';
import { Badge, Button, Empty, Field, Modal, Spinner } from './ui';

type Edit = { mode: 'add' } | { mode: 'replace' | 'remove'; assignment: Assignment };
const kinds = Object.keys(subjects) as SubjectType[];

export default function ShareButton({ kb }: { kb: KnowledgeBase }) {
  const [open, setOpen] = useState(false);
  return <>
    <Button icon={<Share2 size={14} />} onClick={() => setOpen(true)}>共享</Button>
    {open && <ShareDialog key={kb.id} kb={kb} onClose={() => setOpen(false)} />}
  </>;
}

function ShareDialog({ kb, onClose }: { kb: KnowledgeBase; onClose: () => void }) {
  const notify = useToast();
  const schema = libraryConfigSchema(useKbScope()?.backend, rpc.enterprise);
  const [info, setInfo] = useState<ShareInfo | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0);
  const [edit, setEdit] = useState<Edit | null>(null);
  const [kind, setKind] = useState<SubjectType>('user');
  const [picked, setPicked] = useState('');
  const [roleId, setRoleId] = useState('');

  useEffect(() => {
    let live = true;
    rpc.call<ShareInfo>('shares.list', { kb_id: kb.id })
      .then((next) => { if (live) setInfo(next); })
      .catch((err) => { if (live) setError(errorText(err)); });
    return () => { live = false; };
  }, [kb.id, revision]);

  const refresh = (message = '') => {
    setInfo(null);
    setError(message);
    setEdit(null);
    setRevision((n) => n + 1);
  };
  const shares = info ? ownerShares(info, kb.id) : [];
  const candidates = info ? shareCandidates(info, kb.id, kb.access?.owner) : [];
  const available = candidates.filter((s) => info && !shareRestriction(info.policy, s.subject_type));
  const current = edit && edit.mode !== 'add' ? edit.assignment : null;
  const removing = edit?.mode === 'remove';
  const target = current ?? available.find((s) => s.subject_type === kind && s.subject_id === picked);
  const role = info?.roles.find((r) => r.role_id === roleId);
  const supported = kb.access?.actions;
  const canSubmit = info && target && (removing || (role && !shareRestriction(info.policy, target.subject_type, role, supported)));
  const begin = (next: Edit) => {
    setError('');
    setEdit(next);
    setRoleId('');
    setKind(next.mode === 'add' ? available[0].subject_type : next.assignment.subject_type);
    setPicked('');
  };
  const change = async () => {
    const selection = removing ? current : role;
    if (!selection || !target || busy || !canSubmit) return;
    setBusy(true);
    try {
      await rpc.call('shares.change', {
        kb_id: kb.id, subject_type: target.subject_type, subject_id: target.subject_id,
        role_id: selection.role_id, version: selection.version, remove: removing,
      });
      notify(removing ? '已撤销这条共享，其他来源的授权仍保留' : current ? '已更新共享角色' : '已共享知识库');
      refresh();
    } catch (err) {
      // Never retry a write with a new role version or silently reduce the requested actions.
      refresh(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  const title = !edit ? '共享知识库' : removing ? '撤销共享' : current ? '更换角色' : '新增共享';
  const submit = removing ? '确认撤销' : current ? '保存更改' : '确认共享';
  const allowedKinds = info?.policy.subjects.map((s) => subjects[s]).join('、');
  const blocked = !info ? '' : !info.policy.enabled ? '当前组织或空间已关闭所有者共享'
    : !allowedKinds ? '当前策略未开放任何接收对象'
    : !available.length ? '暂无可新增的共享对象' : '';
  return (
    <Modal title={title} className="share-modal" width={680} onClose={() => { if (!busy) onClose(); }}
      footer={edit ? <>
        <Button disabled={busy} onClick={() => setEdit(null)}>取消</Button>
        <Button variant={removing ? 'danger-solid' : 'primary'} disabled={busy || !canSubmit} onClick={change}>
          {busy && <Spinner />}{submit}
        </Button>
      </> : <Button onClick={onClose}>关闭</Button>}>
      <div className="share-location">{kb.backend?.label} / <b>{kb.name}</b></div>
      {error && <div role="alert" className="error-box">{error}</div>}
      {!info && (error ? <Button icon={<RefreshCw size={14} />} onClick={() => refresh()}>重新加载</Button> : <Empty icon={<Spinner />} title="正在加载共享名单" />)}
      {info && !edit && <>
        <div className="share-policy">
          {blocked || <>可共享给{allowedKinds}。权限上限为{actionText(info.policy.actions)}。</>}
          {info.policy.enabled && info.policy.role_ids?.length === 0 && ' 当前策略不允许共享任何角色。'}
        </div>
        <div className="share-toolbar">
          <strong>我的共享 <Badge>{shares.length}</Badge></strong>
          <button type="button" className="icon-btn" title="刷新共享名单" onClick={() => refresh()}><RefreshCw size={14} /></button>
          <Button variant="primary" icon={<Plus size={14} />} disabled={Boolean(blocked)} onClick={() => begin({ mode: 'add' })}>新增共享</Button>
        </div>
        {shares.length ? (
          <table className="share-table" aria-label="我的共享">
            <thead><tr><th>共享对象</th><th>角色与当前权限</th><th>操作</th></tr></thead>
            <tbody>{shares.map((a) => (
              <tr key={`${a.subject_type}:${a.subject_id}`}>
                <td>{subjectLabel(info, a)}{a.subject_type !== 'all' && <small>{subjects[a.subject_type]}</small>}</td>
                <td>
                  <b>{a.role_name} · v{a.version}</b><small>{a.role_id}</small>{actionText(a.actions)}
                  {info.roles.some((r) => r.role_id === a.role_id && r.version > a.version) && <small>历史版本</small>}
                  {info.roles.some((r) => r.role_id === a.role_id && r.version === a.version &&
                    r.actions.some((action) => !a.actions.includes(action))) && <small>部分权限已收回</small>}
                </td>
                <td>
                  <Button size="sm" variant="ghost" onClick={() => begin({ mode: 'replace', assignment: a })}>更换角色</Button>
                  <Button size="sm" variant="danger" onClick={() => begin({ mode: 'remove', assignment: a })}>撤销</Button>
                </td>
              </tr>
            ))}</tbody>
          </table>
        ) : <Empty icon={<Users size={28} />} title="暂无共享记录" />}
        <p className="field-hint">此处仅列出你发起的有效共享。管理员授权和其他独立授权分别生效。</p>
      </>}
      {info && edit && <>
        {current ? (
          <div className="share-policy">
            {subjects[kind]} · <b>{subjectLabel(info, current)}</b>
            <div>当前角色为「{current.role_name}」v{current.version} · {current.role_id}</div>
            <div>{actionText(current.actions)}</div>
          </div>
        ) : <Recipient info={info} kind={kind} picked={picked} candidates={candidates}
          onKind={(value) => { setKind(value); setPicked(''); setRoleId(''); }}
          onPick={setPicked} busy={busy} />}
        {removing ? (
          <p className="confirm-text">确认撤销这条共享？管理员授权、其他组授权和独立文档权限仍会保留。</p>
        ) : <>
          <div className="field-label">知识角色</div>
          <div className="share-roles" role="radiogroup" aria-label="知识角色">
            {info.roles.map((r) => {
              const reason = shareRestriction(info.policy, kind, r, supported);
              return <label key={r.role_id} className="share-role">
                <input type="radio" name="role" checked={roleId === r.role_id} disabled={busy || Boolean(reason)}
                  onChange={() => setRoleId(r.role_id)} />
                <span>
                  <b>{r.name} · v{r.version}</b>
                  <small>{r.scope === 'platform' ? '平台模板' : '组织角色'} · {r.role_id}</small>
                  {r.description && <small>{r.description}</small>}
                  {actionText(r.actions)}
                  {reason && <small className="field-error">{reason}</small>}
                </span>
              </label>;
            })}
          </div>
          {!info.roles.length && <div className="share-policy">当前没有启用的知识角色</div>}
          {current && <p className="field-hint">保存后按所选版本重新授权，包含该角色当前列出的全部权限。</p>}
          {role?.actions.includes('update') && <p className="field-hint">可重新解析单篇资料，不支持原位替换原件。</p>}
          {role?.actions.includes('config') && (
            <p className="field-hint">{schema ? '可修改库名、说明、分块参数和 Wiki 开关。' : '配置仅包括库名和说明。'}</p>
          )}
        </>}
      </>}
    </Modal>
  );
}

function Recipient({ info, kind, picked, candidates, onKind, onPick, busy }: {
  info: ShareInfo; kind: SubjectType; picked: string; candidates: Subject[];
  onKind: (value: SubjectType) => void; onPick: (id: string) => void; busy: boolean;
}) {
  const options = candidates.filter((s) => s.subject_type === kind);
  return <>
    <div className="share-kinds" role="group" aria-label="共享对象类型">
      {kinds.map((key) => {
        const reason = shareRestriction(info.policy, key);
        return <Button key={key} aria-pressed={key === kind} disabled={busy || Boolean(reason)} title={reason}
          onClick={() => onKind(key)}>{subjects[key]}{reason && '（策略限制）'}</Button>;
      })}
    </div>
    {!options.length ? <p className="field-hint">此类型没有可新增的共享对象。</p> : kind === 'all' ? (
      <label className="share-policy"><input type="checkbox" checked={picked === 'all'} disabled={busy}
        onChange={(e) => onPick(e.currentTarget.checked ? 'all' : '')} /> 共享给当前和以后加入本组织的所有成员</label>
    ) : (
      <Field label="共享给">
        <select className="select" value={picked} disabled={busy} onChange={(e) => onPick(e.currentTarget.value)}>
          <option value="" disabled>请选择{subjects[kind]}</option>
          {options.map((s) => <option key={s.subject_id} value={s.subject_id}>{subjectLabel(info, s)}</option>)}
        </select>
      </Field>
    )}
  </>;
}
