import { Alert } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { errorText, requestManagement } from './management.js';
import { ROLE_SCOPE, SUBJECTS, actionLabels, toggleItem } from './access.js';
import { policyBody, recipients, roleRestriction, shareableRoles } from './sharing.js';
import { ActionGrid, Choice, Editor, Field } from './Controls.jsx';
import ResourceLabel from './ResourceLabel.jsx';

function RoleLimit({ roles, draft, parent, set, busy }) {
  const restricted = parent && parent.role_ids !== null;
  const all = draft.role_ids === null;
  const usable = shareableRoles(roles, draft);
  return (
    <Field label="可用角色" tip={restricted ? '只能选择组织开放的角色' : '角色的全部权限点均需符合上限'}>
      {!restricted && <Choice title="所有符合条件的角色" checked={all} disabled={busy}
        detail="包含今后新增且符合条件的角色" onChange={(checked) => set(checked ? null : usable.map((r) => r.role_id))} />}
      {!all && <div className="choice-grid">
        {roles.map((r) => {
          const blocked = restricted && !parent.role_ids.includes(r.role_id);
          const checked = draft.role_ids.includes(r.role_id);
          const reason = roleRestriction({ ...draft, role_ids: null }, r);
          return <Choice key={r.role_id} title={r.name} checked={checked}
            disabled={busy || blocked || (!checked && !!reason)}
            detail={ROLE_SCOPE[r.scope] + ' · ' + (blocked ? '组织已限制' : reason || actionLabels(r.actions))}
            onChange={(selected) => set(toggleItem(draft.role_ids, r.role_id, selected))} />;
        })}
      </div>}
      <div className={'hint ' + (usable.length ? 'ok' : 'warn')}>
        {usable.length ? '当前可共享的角色有' + usable.map((r) => r.name).join('、') + '。'
          : '目前没有可共享的角色。未选择任何角色时，将收回全部受管范围内的所有者共享。'}
      </div>
    </Field>
  );
}

function Impacts({ preview, names, data }) {
  const { body, impacts } = preview;
  const roles = shareableRoles(data.roles, body);
  return (
    <>
      <div className="hint">
        {body.inherit ? '恢复继承组织共享上限。' : body.enabled
          ? <>允许共享给{recipients(body)}，权限上限为{actionLabels(body.actions)}。
            当前可用角色为{roles.map((r) => r.name).join('、') || '无'}。</> : '关闭所有者共享。'}
      </div>
      {impacts.length ? <div>
        <b className="warning">将收紧 {impacts.length} 条所有者共享</b>
        {impacts.map((item, index) => (
          <div className="detail-line" key={index}>
            <div><ResourceLabel type="library" iconSize={13}>{names.kb(item.kb_id)}</ResourceLabel>
              <small>{names.subject(item)} · {item.role_name}</small>
            </div>
            <span>将失去{actionLabels(item.lost)}</span>
          </div>
        ))}
      </div> : <div className="hint ok">不会收回现有共享权限。</div>}
      <p>管理员独立授权不受影响。已收回的权限需要重新授予，放宽策略不会自动恢复。</p>
    </>
  );
}

export default function PolicyEditor({ data, names, change, busy, denied, close, parent, value }) {
  const [draft, setDraft] = useState(() => {
    if (value.role_ids === null) return value;
    // Space administrators only receive the currently assignable roles.
    const visible = new Set(data.roles.map((r) => r.role_id));
    return { ...value, role_ids: value.role_ids.filter((id) => visible.has(id)) };
  });
  const [inherit, setInherit] = useState(false);
  const [loading, setLoading] = useState(false);
  const [preview, setPreview] = useState();
  const [error, setError] = useState('');
  const pending = useRef(null);
  useEffect(() => () => pending.current?.abort(), []);
  const set = (key) => (next) => {
    setError('');
    setDraft({ ...draft, [key]: next });
  };
  const invalid = !inherit && draft.enabled && (!draft.subjects.length || !draft.actions.length);
  const working = loading || busy;
  const scopeName = parent ? names.space(draft.space_id) : names.tenant;
  const check = async () => {
    const controller = new AbortController();
    const { signal } = controller;
    pending.current = controller;
    setLoading(true);
    setError('');
    const body = { ...policyBody(draft, inherit), tenant_id: data.tenant_id };
    try {
      const { revision, impacts } = await requestManagement('policy-preview', body, signal);
      if (!signal.aborted) setPreview({ body, revision, impacts });
    } catch (ex) {
      if (signal.aborted) return;
      if (ex.status === 401 || ex.status === 403) denied(ex);
      else setError(errorText(ex));
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  };
  const save = async () => {
    const saved = await change('policy', { ...preview.body, revision: preview.revision }, '共享策略已保存');
    if (saved) close();
    else {
      setPreview(undefined);
      setError('策略未保存，请核对当前范围并重新预览。');
    }
  };

  return (
    <Editor title={preview ? '确认共享影响' : parent ? '设置空间共享范围' : '设置组织共享上限'}
      busy={working} onClose={close} onSave={preview ? save : check} back={preview && (() => setPreview())}
      disabled={invalid} danger={!!preview?.impacts.length} saveText={preview ? '确认保存' : '预览影响'}>
      <p className="muted policy-editor-scope">
        <ResourceLabel type={parent ? 'space' : 'tenant'} iconSize={13}>{scopeName}</ResourceLabel>
        <span>{parent ? ' · 只能在组织允许的范围内选择' : ' · 适用于本组织全部受管知识空间'}</span>
      </p>
      {preview ? <Impacts {...{ preview, names, data }} /> : <>
        {parent && <Choice title="继承组织共享上限" detail="移除空间单独设置，今后跟随组织策略"
          checked={inherit} onChange={setInherit} disabled={working} />}
        {!inherit && <>
          <Choice title="允许所有者共享知识库" checked={draft.enabled} onChange={set('enabled')}
            disabled={working || (parent && !parent.enabled)} detail={parent && !parent.enabled && '组织已关闭所有者共享'} />
          {draft.enabled && <>
            <Field label="可共享给">
              <div className="choice-grid">
                {Object.entries(SUBJECTS).map(([key, label]) => {
                  const blocked = parent && !parent.subjects.includes(key);
                  return <Choice key={key} title={label} disabled={working || blocked}
                    detail={blocked && '组织已限制'} checked={draft.subjects.includes(key)}
                    onChange={(checked) => set('subjects')(toggleItem(draft.subjects, key, checked))} />;
                })}
              </div>
            </Field>
            <Field label="可共享权限">
              <ActionGrid value={draft.actions} allowed={parent?.actions} busy={working} compact onChange={set('actions')} />
            </Field>
            <RoleLimit roles={data.roles} draft={draft} parent={parent} set={set('role_ids')} busy={working} />
            {invalid && <p className="warning">请至少选择一种接收对象和一个权限点，或关闭共享。</p>}
          </>}
        </>}
      </>}
      {error && <Alert type="error" showIcon message={error} />}
    </Editor>
  );
}
