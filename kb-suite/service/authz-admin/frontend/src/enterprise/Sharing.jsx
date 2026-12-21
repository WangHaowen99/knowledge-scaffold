import { Button } from 'antd';
import { useState } from 'react';
import { canManageOrganization, isManagedBackend } from './management.js';
import { ROLE_SCOPE, actionLabels } from './access.js';
import { policyFor, recipients, shareableRoles } from './sharing.js';
import { Heading, Panel, SpacePicker } from './Controls.jsx';
import PolicyEditor from './PolicyEditor.jsx';
import ResourceLabel from './ResourceLabel.jsx';
import Icon from './Icon.jsx';

function PolicyPanel({ title, subtitle, policy, roles, onEdit, busy, className }) {
  const allowed = shareableRoles(roles, policy);
  return (
    <Panel title={title} subtitle={subtitle} className={className} tools={onEdit
      ? <Button type="link" icon={<Icon name="Pencil" />} onClick={onEdit} disabled={busy}>设置</Button>
      : <span className="count">只读</span>}>
      <div className="policy-body">
        <div className="detail-line"><small>所有者共享</small>
          {policy.enabled ? <span className="badge green">允许</span> : <span className="badge sand">关闭</span>}</div>
        <div className="detail-line"><small>可共享给</small><span>{policy.enabled ? recipients(policy) : '—'}</span></div>
        <div className="detail-line"><small>可共享权限</small><span>{policy.enabled ? actionLabels(policy.actions) : '—'}</span></div>
        <div className="detail-line"><small>可用角色</small><span className="policy-roles">
          {allowed.length ? allowed.map((r) => (
            <span key={r.role_id} className="policy-role-item">
              <ResourceLabel type="role" iconSize={13}>{r.name}</ResourceLabel>
              <span className="policy-role-scope">（{ROLE_SCOPE[r.scope]}）</span>
            </span>
          )) : '无'}
        </span></div>
      </div>
    </Panel>
  );
}

export default function Sharing(props) {
  const { data, names, space, setSpaceId, busy, go } = props;
  const [edit, setEdit] = useState();
  const spaces = data.spaces.filter((s) => isManagedBackend(s.backend_id));
  const current = isManagedBackend(space?.backend_id) ? space : spaces[0];
  const { parent, effective, inherited } = policyFor(data.policies, current?.space_id);
  const canEdit = canManageOrganization(data.scope);
  return (
    <>
      <Heading title="共享策略" description="空间只能收窄组织允许的共享范围。管理员授权单独生效。">
        {current && (
          <div className="sharing-space-control">
            <span className="sharing-space-label">知识空间</span>
            <SpacePicker {...{ spaces, names, busy }} space={current} onChange={setSpaceId} />
          </div>
        )}
      </Heading>
      <div className="policy-panels">
        <PolicyPanel title="组织共享上限" className="policy-panel policy-panel-org"
          subtitle={<span className="policy-caption">适用于本组织的所有受管知识空间</span>}
          policy={parent} roles={data.roles}
          busy={busy} onEdit={canEdit && (() => setEdit('tenant'))} />
        {current ? <PolicyPanel title="空间生效规则" className="policy-panel policy-panel-space"
          subtitle={<span className="policy-scope">
            <ResourceLabel type="space" className="policy-target">{names.space(current.space_id)}</ResourceLabel>
            <span>{inherited ? '继承组织上限' : '单独设置'}</span>
          </span>}
          policy={effective}
          roles={data.roles} busy={busy} onEdit={() => setEdit('space')} />
          : <section className="panel empty"><h3>暂无可设置的知识空间</h3><p>OJW 只支持查看。</p></section>}
      </div>
      {current && <div className="panel row summary">
        <div><h3>所有者能共享什么？</h3>
          <p>{shareableRoles(data.roles, effective).length
            ? '所有者可在知识插件中向' + recipients(effective) + '共享符合条件的角色。'
            : '当前空间没有可供所有者共享的角色。'}已收回的权限不会自动恢复。</p>
        </div>
        <Button type="link" onClick={() => go('libraries', current.space_id)}>查看知识库授权</Button>
      </div>}
      {edit && <PolicyEditor {...props} close={() => setEdit()} value={edit === 'tenant' ? parent : effective}
        parent={edit === 'space' ? parent : null} />}
    </>
  );
}
