import { Button, Input, Popconfirm, Select } from 'antd';
import { useState } from 'react';
import ManagementTable from './ManagementTable.jsx';
import { ManageScope, managers } from './Administrators.jsx';
import { Choice, Editor, Field, Heading, Panel, Person, Search } from './Controls.jsx';
import Icon from './Icon.jsx';
import ResourceLabel from './ResourceLabel.jsx';
import {
  canManageOrganization, candidates, excludedSubgroups, groupMembers, groupOptions, matches,
  BACKEND, creationBackends, isManagedBackend, newResourceId, spacePolicy,
} from './management.js';

function RecipientFields({ data, names, groupId, space, users, groups, setUsers, setGroups, busy }) {
  const available = data.directory_warning ? [] : data.groups;
  const options = groupOptions(available, excludedSubgroups(data.groups, groupId), (_, id) => names.group(id));
  const common = { mode: 'multiple', allowClear: true, optionFilterProp: 'label', maxTagCount: 6, disabled: busy };
  return <>
    <Field id="members" label={space ? '可建库成员' : '直接成员'}>
      <Select {...common} id="members" placeholder="选择已登记的组织成员" value={users} onChange={setUsers}
        options={data.directory_warning ? [] : candidates(data.users)} notFoundContent="暂无可选成员" />
    </Field>
    <Field id="groups" label={space ? '可建库授权组' : '子授权组'}>
      <Select {...common} id="groups" placeholder="选择授权组" options={options} value={groups}
        onChange={setGroups} labelRender={({ value }) => names.group(value)} notFoundContent="暂无可选授权组" />
    </Field>
  </>;
}

function ResourceEditor({ data, names, group, space, busy, close, change, setSpaceId }) {
  const id = space ? space.space_id : group.group_id;
  const [key] = useState(() => id || newResourceId(space ? 'space' : 'group'));
  const [name, setName] = useState(() => {
    const original = space?.name || group?.name;
    if (!id || (original && original !== id)) return original || '';
    return space ? names.space(id) : names.group(id);
  });
  const backends = creationBackends(data.enabled_backends);
  const [backend, setBackend] = useState(space?.backend_id ?? backends[0]);
  const [all, setAll] = useState(space?.create_all ?? false);
  const [users, setUsers] = useState(space?.create_users || group?.user_ids || []);
  const [groups, setGroups] = useState(space?.create_groups || group?.group_ids || []);
  const type = space ? '空间' : '授权组';
  const title = !id ? '新建' + type : space ? '空间设置' : '管理成员';
  const duplicate = name.trim() !== (space || group).name && (space ? data.spaces : data.groups).some((item) =>
    item.name === name.trim() && (space ? item.space_id : item.group_id) !== id);
  const submit = async () => {
    const saved = space ? await change('space', {
      backend_id: backend,
      ...spacePolicy({
        space_id: key, name: canManageOrganization(data.scope) ? name : space.name || name,
        create_all: all, create_users: users, create_groups: groups,
      }),
    }, '已保存空间与建库权限') : await change('group', {
      group_id: key, name: name.trim(), user_ids: users, group_ids: groups, remove: false,
    }, '已保存授权组');
    if (saved) {
      if (space) setSpaceId(key);
      close();
    }
  };
  return (
    <Editor {...{ title, busy }} onClose={close} onSave={submit} disabled={!name.trim() || duplicate}
      saveText={id ? '保存修改' : '创建' + type}>
      <Field label={type + '名称'} id="name">
        <Input id="name" maxLength={512} size="large" autoFocus placeholder={'输入' + type + '名称'} value={name}
          disabled={busy || (space && !canManageOrganization(data.scope))} onChange={(e) => setName(e.target.value)} />
        {duplicate && <small className="warning">此名称已使用，请选择其他名称。</small>}
      </Field>
      {space && <Field label="知识后端" tip={id ? '创建后不可更改' : undefined}>
        {id || backends.length === 1 ? <span className="badge blue">{BACKEND[backend]}</span> : (
          <div className="choice-grid">
            {backends.map((item) => <Choice key={item} title={BACKEND[item]} radio="backend" disabled={busy}
              checked={item === backend} onChange={() => setBackend(item)} />)}
          </div>
        )}
      </Field>}
      {space && <Field label="建库权限">
        <div className="choice-grid">
          <Choice title="组织全员" radio="create" checked={all} disabled={busy} onChange={() => setAll(true)} />
          <Choice title="指定成员或组" radio="create" checked={!all} disabled={busy} onChange={() => setAll(false)} />
        </div>
      </Field>}
      {!all && <RecipientFields {...{ data, names, space, users, groups, setUsers, setGroups, busy }} groupId={group?.group_id} />}
      {!space ? <div className="hint">子组成员同时获得本组权限。成员变更会影响相关的建库权限与内容授权。</div>
        : all ? <div className="hint">组织内所有有效成员均可建库，原指定名单将清空。</div>
          : !users.length && !groups.length && <div className="hint warn">名单为空，保存后无人可以在此空间建库。</div>}
    </Editor>
  );
}

function Recipients({ labels, items, empty }) {
  const [expanded, setExpanded] = useState(false);
  const entries = items || (labels || []).map((label, index) => ({ key: String(index), label, type: 'user' }));
  if (!entries.length) return <span className="muted">{empty}</span>;
  const visible = expanded ? entries : entries.slice(0, 4);
  return (
    <span className="recipient-list">
      {visible.map((entry, index) => (
        <span key={entry.key} className="recipient-item">
          {index > 0 && <span className="recipient-sep">、</span>}
          {entry.type === 'group' ? (
            <ResourceLabel type="group" className="resource-compact" iconSize={12}>{entry.label}</ResourceLabel>
          ) : entry.label}
        </span>
      ))}
      {entries.length > 4 && <Button type="link" size="small" onClick={() => setExpanded(!expanded)}>
        {expanded ? '收起' : '另有 ' + (entries.length - 4) + ' 项'}
      </Button>}
    </span>
  );
}

export function Spaces(props) {
  const { data, names, busy, go } = props;
  const [edit, setEdit] = useState();
  const [admin, setAdmin] = useState();
  const [search, setSearch] = useState('');
  const canEdit = canManageOrganization(data.scope);
  const canCreate = canEdit && creationBackends(data.enabled_backends).length > 0;
  const spaces = data.spaces.filter((s) => isManagedBackend(s.backend_id)
    && matches(search, names.space(s.space_id), BACKEND[s.backend_id]));
  const columns = [
    { title: '空间名称', width: '22%', render: (_, s) => <Person type="space" label={names.space(s.space_id)} /> },
    { title: '知识后端', width: 98, render: (_, s) => <span className="count">{BACKEND[s.backend_id]}</span> },
    { title: '知识库', width: 74, render: (_, s) => data.kbs.filter((k) => k.space_id === s.space_id).length + ' 个' },
    { title: '空间管理员', width: '20%', render: (_, s) => (
      <Recipients labels={managers(data, 'space', s.space_id).map(names.user)} empty="未指定" />
    ) },
    { title: '可建库成员或组', render: (_, s) => s.create_all ? (
      <ResourceLabel type="all" className="resource-compact" iconSize={12}>组织全员</ResourceLabel>
    ) : (
      <Recipients items={[
        ...s.create_users.map((id) => ({ key: 'u:' + id, label: names.user(id), type: 'user' })),
        ...s.create_groups.map((id) => ({ key: 'g:' + id, label: names.group(id), type: 'group' })),
      ]} empty="无人可建库" />
    ) },
    { title: '操作', width: canEdit ? 228 : 154, align: 'right', render: (_, s) => (
      <>
        <Button type="link" size="small" disabled={busy} onClick={() => go('libraries', s.space_id)}>查看知识库</Button>
        {canEdit && <Button type="link" size="small" disabled={busy} onClick={() => setAdmin(s.space_id)}>管理员</Button>}
        <Button type="link" size="small" disabled={busy} onClick={() => setEdit(s)}>设置</Button>
      </>
    ) },
  ];
  return (
    <>
      <Heading title="知识空间" description={canEdit ? '按空间指定管理员，设置哪些成员或组可以建库。' : '设置受管空间中哪些成员或组可以建库。'}>
        {canCreate && <Button icon={<Icon name="Plus" />} type="primary" disabled={busy}
          onClick={() => setEdit({})}>新建空间</Button>}
      </Heading>
      <Panel title={names.tenant + '的空间'} count={spaces.length}
        tools={<Search label="搜索空间" value={search} onChange={setSearch} />}>
        <ManagementTable rowKey="space_id" dataSource={spaces} columns={columns} width={860}
          empty={search ? '未找到匹配的空间' : '暂无可管理的知识空间'} />
      </Panel>
      {edit && <ResourceEditor {...{ data, names, busy }} change={props.change} setSpaceId={props.setSpaceId}
        space={edit} close={() => setEdit()} />}
      {admin && canEdit && <ManageScope {...props} spaceId={admin} close={() => setAdmin()} />}
    </>
  );
}

export function Groups(props) {
  const { data, names, busy, change, go } = props;
  const [edit, setEdit] = useState();
  const [search, setSearch] = useState('');
  const canEdit = canManageOrganization(data.scope);
  const tree = new Map(data.groups.map((g) => [g.group_id, g]));
  const members = (g) => [...g.user_ids.map(names.user), ...g.group_ids.map(names.group)];
  const rows = data.groups.filter((g) => matches(search, g.name, ...members(g)));
  const columns = [
    { title: '组名称', width: '25%', render: (_, g) => <Person label={names.group(g.group_id)} type="group" color="purple" /> },
    { title: '直接成员与子组', render: (_, g) => <Recipients items={[
      ...g.user_ids.map((id) => ({ key: 'u:' + id, label: names.user(id), type: 'user' })),
      ...g.group_ids.map((id) => ({ key: 'g:' + id, label: names.group(id), type: 'group' })),
    ]} empty="暂无成员" /> },
    { title: '含子组共计', width: '17%', render: (_, g) => groupMembers(tree, g.group_id).size + ' 人' },
  ];
  if (canEdit) columns.push({
    title: '操作', align: 'right', width: 155, render: (_, g) => (
      <>
        <Button type="link" size="small" disabled={busy} onClick={() => setEdit(g)}>管理成员</Button>
        <Popconfirm title="删除授权组" description={'确认删除「' + g.name + '」？这会影响相关的建库和内容授权。'}
          okButtonProps={{ danger: true }} onConfirm={() => change('group', {
            group_id: g.group_id, name: g.name, user_ids: g.user_ids, group_ids: g.group_ids, remove: true,
          }, '已删除授权组')}>
          <Button type="link" className="remove" size="small" disabled={busy}>删除</Button>
        </Popconfirm>
      </>
    ),
  });
  return (
    <>
      <Heading title="授权组" description={canEdit ? '成员变动会影响授权组的访问权限。支持嵌套授权组。' : '授权组由组织知识管理员维护。'}>
        {canEdit && <Button type="primary" icon={<Icon name="Plus" />} disabled={busy}
          onClick={() => setEdit({})}>新建授权组</Button>}
      </Heading>
      <Panel title="组织授权组" count={rows.length} tools={<>
        <Search label="搜索组名或成员" value={search} onChange={setSearch} />
        <Button type="link" onClick={() => go('libraries')}>去分配权限 <Icon name="ArrowRight" /></Button>
      </>}>
        <ManagementTable rowKey="group_id" dataSource={rows} columns={columns} width={610}
          empty={search ? '未找到匹配的授权组' : '暂无授权组'} />
      </Panel>
      {edit && canEdit && <ResourceEditor {...{ data, names, busy, change }} group={edit} close={() => setEdit()} />}
    </>
  );
}
