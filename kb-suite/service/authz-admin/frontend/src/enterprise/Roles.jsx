import { Button, Input, Select } from 'antd';
import { useState } from 'react';
import { canManageOrganization, matches } from './management.js';
import { ROLE_SCOPE, actionLabels, canEditRole, roleBody } from './access.js';
import { ActionGrid, Badge, Editor, Field, Heading, Panel, Search } from './Controls.jsx';
import Icon from './Icon.jsx';
import ManagementTable from './ManagementTable.jsx';

function RoleEditor({ data, names, original, copy, toggle, close, change, busy }) {
  const editing = original && !copy;
  const [draft, setDraft] = useState(() => ({
    name: original ? original.name + (copy ? '副本' : '') : '',
    description: original?.description || '',
    scope: editing ? original.scope : 'tenant',
    enabled: toggle ? !original.enabled : editing ? original.enabled : true,
    actions: original?.actions || ['read'],
  }));
  const set = (key) => (value) => setDraft({ ...draft, [key]: value });
  const verb = draft.enabled ? '启用' : '停用';
  const title = toggle ? verb + '知识角色' : editing ? '编辑知识角色' : copy ? '复制知识角色' : '新建知识角色';
  const save = async () => {
    const feedback = toggle ? '已' + verb + '角色' : editing ? '已保存新版知识角色' : '已创建知识角色';
    if (await change('role', roleBody(draft, original, copy), feedback)) close();
  };
  const inPlatform = draft.scope === 'platform';
  const scopeName = inPlatform ? '所有组织' : names.tenant;
  const blank = !draft.name.trim() || !draft.actions.length;
  if (toggle) return (
    <Editor {...{ title, busy }} width={546} onClose={close} onSave={save}
      danger={!draft.enabled} saveText={'确认' + verb}>
      <p>确认{verb}{scopeName}的「{draft.name}」v{original.version}？</p>
      <div className={'hint ' + (draft.enabled ? '' : 'warn')}>
        {draft.enabled ? '启用后可以重新分配角色。已收回的权限不会自动恢复。'
          : <>当前有 <b>{original.usage_count}</b> 条授权使用该角色。停用将永久收回所有版本的有效授权，重新启用也不会恢复。其他独立授权不受影响。</>}
      </div>
    </Editor>
  );
  return (
    <Editor {...{ title, busy }} onClose={close} onSave={save} disabled={blank} saveText={editing ? '保存修改' : '创建角色'}>
      <div className="form-row">
        <Field id="role-name" label="角色名称">
          <Input id="role-name" size="large" placeholder="例如 项目评审员" autoFocus maxLength={512}
            value={draft.name} disabled={busy} onChange={(e) => set('name')(e.target.value)} />
        </Field>
        {!editing && data.scope === 'platform' && <Field label="适用范围" id="role-scope">
          <Select id="role-scope" size="large" disabled={busy} value={draft.scope} onChange={set('scope')}
            options={Object.entries(ROLE_SCOPE).map(([value, label]) => ({ value, label }))} />
        </Field>}
      </div>
      <Field id="description" label="角色描述" tip="选填">
        <Input id="description" size="large" maxLength={512} placeholder="说明角色的用途" disabled={busy}
          value={draft.description} onChange={(e) => set('description')(e.target.value)} />
      </Field>
      <Field label="平台权限点" tip="作用于整个 DA 知识库">
        <ActionGrid value={draft.actions} onChange={set('actions')} busy={busy} />
      </Field>
      <small>下载、更新和删除资料需要阅读与检索权限。上传资料可单独授予。</small>
      {!draft.actions.length && <p role="alert" className="warning">请至少选择一个权限点。</p>}
      <div className="hint">
        {editing ? <>{scopeName}当前有 {original.usage_count} 条授权使用该角色。
          保存后已有授权保留原版本，重新分配时使用新版。{!draft.enabled && '此角色将保持停用。'}</>
          : <>角色适用于{scopeName}。{copy && '副本与原角色独立更新。'}创建角色不会自动授予权限。</>}
      </div>
    </Editor>
  );
}

export default function Roles({ data, names, change, busy, go }) {
  const [edit, setEdit] = useState();
  const [search, setSearch] = useState('');
  const canCreate = canManageOrganization(data.scope);
  const rows = data.roles.filter((r) => matches(search, r.name, r.description, actionLabels(r.actions), ROLE_SCOPE[r.scope]))
    .sort((a, b) => Number(a.scope === 'platform') - Number(b.scope === 'platform'));
  const columns = [
    { title: '角色名称', width: '22%', render: (_, r) => (
      <><Badge role={r}>{r.name}</Badge> <span className="muted">v{r.version}</span>
        {!r.enabled && <span className="warning"> 已停用</span>}
        {r.description && <small>{r.description}</small>}</>
    ) },
    { title: '来源', width: '18%', render: (_, r) => {
      const origin = r.copied_from && data.roles.find((o) => o.role_id === r.copied_from);
      return <>{ROLE_SCOPE[r.scope]}{origin && <small>复制自「{origin.name}」</small>}</>;
    } },
    { title: '平台权限点', render: (_, r) => actionLabels(r.actions) },
  ];
  if (canCreate) columns.push({
    title: '操作', width: 188, align: 'right', render: (_, r) => {
      const editable = canEditRole(data.scope, r.scope);
      return <>
        {editable && <Button type="link" size="small" disabled={busy} onClick={() => setEdit({ original: r })}>编辑</Button>}
        <Button type="link" size="small" disabled={busy} icon={<Icon name="Copy" size={16} />}
          onClick={() => setEdit({ original: r, copy: true })}>复制</Button>
        {editable && <Button type="link" size="small" className={r.enabled ? 'remove' : undefined} disabled={busy}
          onClick={() => setEdit({ original: r, toggle: true })}>{r.enabled ? '停用' : '启用'}</Button>}
      </>;
    },
  });
  return (
    <>
      <Heading title="知识角色" description={canCreate ? '平台模板可直接使用，也可复制为组织自定义角色。'
        : '可分配的知识角色由平台和组织知识管理员维护。'}>
        {canCreate && <Button type="primary" icon={<Icon name="Plus" />} disabled={busy}
          onClick={() => setEdit({})}>新建角色</Button>}
      </Heading>
      <Panel title="角色列表" count={rows.length} tools={<>
        <Search label="搜索角色或权限点" value={search} onChange={setSearch} />
        <Button type="link" onClick={() => go('libraries')}>去分配权限 <Icon name="ArrowRight" /></Button>
      </>}>
        <ManagementTable rowKey="role_id" columns={columns} dataSource={rows} width={680}
          empty={search ? '未找到匹配的角色' : '暂无可用角色'} />
      </Panel>
      {edit && canCreate && <RoleEditor {...edit} {...{ data, names, change, busy }} close={() => setEdit()} />}
    </>
  );
}
