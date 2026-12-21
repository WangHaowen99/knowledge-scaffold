import { Button, Popconfirm, Select } from 'antd';
import { useState } from 'react';
import { ROLE, candidates, isManagedBackend, scopeRoles, spaceLabel } from './management.js';
import { Editor, Field, Heading, Panel } from './Controls.jsx';
import Icon from './Icon.jsx';
import ManagementTable from './ManagementTable.jsx';
import ResourceLabel from './ResourceLabel.jsx';

export function managers(data, role, spaceId) {
  return data.scopes.filter((s) => s.role === role && (role === 'tenant' || spaceId === s.space_id))
    .map((s) => s.user_id);
}

export function ManageScope({ data, names, busy, change, spaceId, close }) {
  const role = spaceId ? 'space' : 'tenant';
  const [member, setMember] = useState();
  const assigned = managers(data, role, spaceId);
  const choices = candidates(data.users, assigned);
  const submit = async (user_id, remove) => {
    const saved = await change('scope', { role, user_id, space_id: spaceId, remove },
      remove ? '已移除管理角色' : '已指派管理角色');
    if (saved) setMember(undefined);
  };
  const space = data.spaces.find((s) => s.space_id === spaceId);
  const authorized = scopeRoles(data.scope, data.spaces).includes(role) &&
    (!spaceId || isManagedBackend(space?.backend_id));
  if (!authorized) return null;
  return (
    <Editor title="设置管理员" width={546} busy={busy} onClose={close}>
      <div className="scope-editor-head">
        <ResourceLabel type={spaceId ? 'space' : 'tenant'} iconSize={14}>
          {spaceId ? spaceLabel(space, names) : names.tenant}
        </ResourceLabel>
        <span className="muted">·</span>
        <b>{ROLE[role]}</b>
      </div>
      {!data.directory_warning && <Field label="组织成员" id="member">
        <div className="controls">
          <Select id="member" value={member} disabled={busy} showSearch optionFilterProp="label"
            placeholder="选择已登记的组织成员" options={choices} notFoundContent="暂无可指派的成员" onChange={setMember} />
          <Button type="primary" disabled={busy || !choices.some((o) => o.value === member)}
            icon={<Icon name="UserRoundPlus" />} onClick={() => submit(member, false)}>确认指派</Button>
        </div>
      </Field>}
      <div>
        {assigned.length ? assigned.map((id) => (
          <div key={id} className="detail-line">{names.user(id)}
            <Popconfirm title="移除管理角色" description={'确认移除 ' + names.user(id) + ' 的' + ROLE[role] + '角色？'}
              okText="确认移除" onConfirm={() => submit(id, true)} okButtonProps={{ danger: true }}>
              <Button type="link" className="remove" size="small" disabled={busy}>移除</Button>
            </Popconfirm>
          </div>
        )) : <p className="muted">暂未指定管理员</p>}
      </div>
      <div className="hint">每次指派和移除都会立即生效。管理身份不包含建库权和内容权限。</div>
    </Editor>
  );
}

export default function Administrators(props) {
  const { data, names, busy } = props;
  const [edit, setEdit] = useState();
  const roles = scopeRoles(data.scope, data.spaces);
  const rows = [];
  if (data.scope === 'platform') rows.push({ role: 'platform', label: '所有组织' });
  if (data.scope !== 'space') rows.push({ role: 'tenant', label: names.tenant });
  for (const space of data.spaces) {
    if (isManagedBackend(space.backend_id)) {
      rows.push({ role: 'space', spaceId: space.space_id, label: spaceLabel(space, names) });
    }
  }
  const columns = [
    { title: '管理身份', width: '24%', render: (_, row) => <b>{ROLE[row.role]}</b> },
    { title: '管理范围', width: '25%', dataIndex: 'label', render: (label, row) => (
      <ResourceLabel type={row.role === 'space' ? 'space' : 'tenant'} iconSize={14}>{label}</ResourceLabel>
    ) },
    { title: '管理员', render: (_, row) => row.role === 'platform' ? '当前账号（我）'
      : managers(data, row.role, row.spaceId).map(names.user).join('、') || '未指定' },
    { title: '操作', width: 135, align: 'right', render: (_, row) => roles.includes(row.role)
      ? <Button type="link" size="small" disabled={busy} onClick={() => setEdit(row)}>设置管理员</Button>
      : <span className="muted">{row.role === 'platform' ? '由平台配置' : '只读'}</span> },
  ];
  return (
    <>
      <Heading title="管理范围" description="管理范围与内容权限相互独立，查看库内资料仍需获得知识库授权。" />
      <Panel title="各级管理员">
        <ManagementTable rowKey={(row) => row.role + ':' + row.spaceId} dataSource={rows} width={610}
          columns={columns} empty="暂无管理范围" />
      </Panel>
      {edit && <ManageScope {...props} spaceId={edit.spaceId} close={() => setEdit()} />}
    </>
  );
}
