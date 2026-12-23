import { Button, Select } from 'antd';
import { useMemo, useState } from 'react';
import { BACKEND, canManageOrganization, groupRoster, isManagedBackend, matches } from './management.js';
import { ROLE_SCOPE, SOURCES, actionLabels, libraryAssignments } from './access.js';
import { policyFor, shareableRoles } from './sharing.js';
import { Badge, Editor, Heading, Panel, Person, Search, SpacePicker } from './Controls.jsx';
import Icon from './Icon.jsx';
import Permissions, { Lookup, RevokeShare } from './Permissions.jsx';
import ManagementTable from './ManagementTable.jsx';
import AccessOverview from './AccessOverview.jsx';
import ResourceLabel from './ResourceLabel.jsx';

function SharingSummary({ data, space, go }) {
  const { effective } = policyFor(data.policies, space.space_id);
  const roles = shareableRoles(data.roles, effective);
  const summary = !effective.enabled ? '当前空间已关闭所有者共享'
    : !roles.length ? '当前空间没有可共享的角色' : '所有者可共享' + actionLabels(roles.flatMap((r) => r.actions));
  return <>
    <span className="controls"><Icon name="ShieldCheck" />{summary}</span>
    <Button type="link" onClick={() => go('policy', space.space_id)}>共享策略</Button>
  </>;
}

function GroupMembers({ names, groupId, members, close }) {
  const [search, setSearch] = useState('');
  const rows = members.filter(({ user }) => matches(search, user, names.user(user)));
  const columns = [
    { title: '成员', width: '45%', render: (_, { user }) => <Person label={names.user(user)} color="blue" /> },
    { title: '加入方式', render: (_, { groups }) => groups.map((id) => (
      <div key={id} className="group-join-line">{id === groupId ? '直接加入' : (
        <>来自子组 · <ResourceLabel type="group" className="resource-compact" iconSize={12}>{names.group(id)}</ResourceLabel></>
      )}</div>
    )) },
  ];
  return (
    <Editor title={names.group(groupId) + ' · ' + members.length + ' 人'} onClose={close} width={550}>
      {members.length ? <>
        <Search label="搜索姓名或账号" value={search} onChange={setSearch} />
        <ManagementTable columns={columns} dataSource={rows} rowKey="user" width={420} empty="未找到匹配的成员" />
      </> : <p className="muted">此授权组暂无可见成员。</p>}
    </Editor>
  );
}

function AccessList({ data, library, names, space, go, busy, open }) {
  const [groupId, setGroupId] = useState(null);
  const rows = [{ subject_type: 'user', subject_id: library.owner, source: 'ownership' },
    ...libraryAssignments(data, library)];
  const rosters = useMemo(() => {
    const byId = new Map(data.groups.map((group) => [group.group_id, group]));
    const visible = new Set(data.users.map((user) => user.user_id));
    const result = new Map();
    if (!data.directory_warning) {
      for (const { subject_type, subject_id } of libraryAssignments(data, library)) {
        if (subject_type === 'group' && byId.has(subject_id) && !result.has(subject_id)) {
          result.set(subject_id, groupRoster(byId, subject_id, visible));
        }
      }
    }
    return result;
  }, [data, library]);
  const roles = new Map(data.roles.map((r) => [r.role_id, r]));
  const columns = [
    { title: '成员或组', width: '22%', render: (_, row) => row.subject_type === 'group' && rosters.has(row.subject_id) ? (
      <button type="button" className="person group-link" disabled={busy} aria-haspopup="dialog"
        onClick={() => setGroupId(row.subject_id)}>
        <span className="avatar purple"><Icon name="UsersRound" /></span>
        <span className="group-link-body">
          <span className="group-link-name">{names.subject(row)}</span>
          <small className="group-link-action">查看成员（{rosters.get(row.subject_id).length}）<Icon name="ChevronRight" size={12} /></small>
        </span>
      </button>
    ) : (
      <Person label={names.subject(row)} type={row.subject_type}
        color={row.subject_type === 'group' ? 'purple' : row.source === 'ownership' ? 'brand'
          : row.source === 'owner' ? 'sand' : 'blue'} />
    ) },
    { title: '知识角色', width: '18%', render: (_, row) => {
      if (row.source === 'ownership') return <Badge>所有者</Badge>;
      const role = roles.get(row.role_id);
      const ambiguous = data.roles.some((r) => r.name === row.role_name && r.role_id !== row.role_id);
      return <div className="role-cell">
        <Badge role={role}>{row.role_name}</Badge>
        <small>{role && ambiguous && ROLE_SCOPE[role.scope] + ' · '}
          {role && role.version !== row.version && '历史版本 '}v{row.version}</small>
      </div>;
    } },
    { title: '实际权限', render: (_, row) => {
      if (row.source === 'ownership') return '管理知识库及全部内容';
      const role = roles.get(row.role_id);
      const reduced = row.source === 'owner' && role?.version === row.version
        && role.actions.some((a) => !row.actions.includes(a));
      return <span className="abilities">{actionLabels(row.actions)}
        {reduced && <small className="warning">部分权限已收回</small>}</span>;
    } },
    { title: '授权来源', width: '16%', render: (_, row) => <>
      {SOURCES[row.source]}{row.actor_id && <small>{names.user(row.actor_id)}</small>}
    </> },
    { title: '操作', width: 128, align: 'right', render: (_, row) => {
      if (row.source === 'owner') return (
        <Button className="remove" type="link" size="small" disabled={busy}
          onClick={() => open({ mode: 'revoke-share', row })}>收回共享</Button>
      );
      if (row.source !== 'admin') return <span className="muted">—</span>;
      return <>
        {!data.directory_warning && <Button type="link" size="small" disabled={busy}
          onClick={() => open({ mode: 'edit', row })}>修改</Button>}
        <Button className="remove" type="link" size="small" disabled={busy}
          onClick={() => open({ mode: 'remove', row })}>移除</Button>
      </>;
    } },
  ];
  return (
    <Panel title="访问名单" count={rows.length} footer={<SharingSummary {...{ data, space, go }} />}>
      <ManagementTable dataSource={rows} width={680} columns={columns}
        rowKey={(r) => [r.source, r.subject_type, r.subject_id].join('|')} />
      {rosters.has(groupId) && <GroupMembers names={names} groupId={groupId} members={rosters.get(groupId)}
        close={() => setGroupId(null)} />}
    </Panel>
  );
}

export default function Libraries(props) {
  const { data, names, busy, space, spaceIds, selectSpaces, libraries, library, selectLibrary, go } = props;
  const [dialog, setDialog] = useState(null);
  const close = () => setDialog(null);
  const managed = isManagedBackend(library?.backend_id);
  const organization = canManageOrganization(data.scope);
  const multiple = !organization && data.spaces.length > 1;
  const options = libraries.map((k) => ({ value: k.kb_id, label: names.kb(k.kb_id) + ' · ' + BACKEND[k.backend_id] }));
  if (libraries.length && space?.backend_id !== 'ojw') options.unshift({ value: '', label: '全部知识库' });
  return (
    <>
      <Heading title="知识库授权">
        {managed && !data.directory_warning && <>
          <Button icon={<Icon name="UserRoundSearch" />} disabled={busy}
            onClick={() => setDialog({ mode: 'lookup' })}>查个人权限</Button>
          <Button type="primary" icon={<Icon name="UserRoundPlus" />} disabled={busy}
            onClick={() => setDialog({ mode: 'assign' })}>分配权限</Button>
        </>}
      </Heading>
      <section className="panel scope">
        <div><span>知识空间{multiple && '（至少选择一个）'}</span>
          <SpacePicker {...{ names, space }} spaces={data.spaces} allowAll={organization}
            multiple={multiple ? spaceIds : undefined} busy={busy || (!organization && !multiple)}
            onChange={(value) => {
              if (!multiple) selectSpaces(value ? [value] : []);
              else if (value.length) selectSpaces(value);
            }} />
        </div>
        <Icon name="ChevronRight" />
        <div><span>知识库</span>
          <Select size="large" aria-label="切换知识库" prefix={<Icon name="BookOpen" />}
            showSearch optionFilterProp="label" value={library?.kb_id ?? options[0]?.value} onChange={selectLibrary}
            placeholder="暂无知识库" disabled={!libraries.length || busy}
            labelRender={library ? () => (
              <>{names.kb(library.kb_id)} <span className="count">{BACKEND[library.backend_id]}</span></>
            ) : undefined}
            options={options} />
        </div>
        {isManagedBackend(space?.backend_id) && <Button icon={<Icon name="FolderClosed" />} disabled={busy}
          onClick={() => go('spaces')}>管理空间</Button>}
      </section>
      {!libraries.length ? (
        <section className="panel empty">
          <Icon name="BookOpen" size={32} />
          <h3>{space ? '这个空间还没有知识库' : data.spaces.length ? '当前范围还没有知识库' : '当前组织暂无知识空间'}</h3>
          {isManagedBackend(space?.backend_id) && <p>有建库权限的成员可在工作台知识插件中选择此空间创建私有知识库。创建后请刷新名单。</p>}
          {!space && canManageOrganization(data.scope) && <Button type="primary" onClick={() => go('spaces')}>前往知识空间</Button>}
        </section>
      ) : !library ? (
        <AccessOverview key={JSON.stringify(spaceIds)} {...props} />
      ) : managed ? (
        <AccessList key={library.kb_id} {...props} open={setDialog} />
      ) : (
        <Panel title="访问名单" tools={<span className="badge sand">OJW 只读</span>}>
          <div className="inset"><Person label={names.user(library.owner)} />
            <p>登记所有者 · 此知识库使用原生权限，暂不支持分配角色和共享。</p></div>
        </Panel>
      )}
      {managed && dialog?.mode === 'lookup' && <Lookup {...props} close={close} />}
      {managed && dialog?.mode === 'revoke-share' && <RevokeShare {...props} row={dialog.row} close={close} />}
      {managed && ['assign', 'edit', 'remove'].includes(dialog?.mode) && <Permissions {...props} {...dialog} close={close} />}
    </>
  );
}
