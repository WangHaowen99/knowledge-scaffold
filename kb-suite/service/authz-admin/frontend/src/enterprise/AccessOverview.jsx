import { Button } from 'antd';
import { useMemo, useState } from 'react';
import { ROLE_SCOPE, SOURCES, actionLabels } from './access.js';
import { BACKEND } from './management.js';
import { accessIndex, accessPage } from './overview.js';
import { Panel, Person, Search } from './Controls.jsx';
import ManagementTable from './ManagementTable.jsx';
import { Lookup } from './Permissions.jsx';
import ResourceLabel from './ResourceLabel.jsx';

const pageSize = 10;

function Origins({ grants, names, roles }) {
  return grants.map((grant) => {
    if (grant.source === 'ownership') {
      return (
        <div className="grant-origin" key="ownership">
          <ResourceLabel type="role" className="origin-role origin-owner" iconSize={13}>知识库所有者</ResourceLabel>
        </div>
      );
    }
    const role = roles.get(grant.role_id);
    const scopeText = role && ROLE_SCOPE[role.scope];
    const outdated = role && role.version !== grant.version;
    return (
      <div className="grant-origin" key={[grant.source, grant.subject_type, grant.subject_id].join('|')}>
        <div className="origin-head">
          <ResourceLabel type="role" className="origin-role" iconSize={13}>{grant.role_name}</ResourceLabel>
          <small className="origin-version">{scopeText}{scopeText ? ' ' : ''}{outdated ? '历史版本 ' : ''}v{grant.version}</small>
        </div>
        <small className="origin-meta">
          <span>{SOURCES[grant.source]}</span>
          <span aria-hidden="true"> · </span>
          {grant.subject_type === 'user' ? (
            <span>直接授权</span>
          ) : (
            <ResourceLabel type={grant.subject_type === 'group' ? 'group' : 'all'} className="resource-compact" iconSize={12}>
              {names.subject(grant)}
            </ResourceLabel>
          )}
        </small>
      </div>
    );
  });
}

export default function AccessOverview(props) {
  const { data, names, libraries, selectLibrary, busy } = props;
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const [detail, setDetail] = useState(null);
  const index = useMemo(() => accessIndex(data, libraries), [data, libraries]);
  const roles = useMemo(() => new Map(data.roles.map((r) => [r.role_id, r])), [data]);
  const { rows, total } = useMemo(() => accessPage(index, names, search, page, pageSize),
    [index, names, search, page]);
  const columns = [
    { title: '成员', width: '21%', render: (_, { user }) => <Person label={names.user(user)} color="blue" /> },
    { title: '知识库 / 知识空间', width: '21%', render: (_, { library }) => (
      <div className="library-stack">
        <button className="group-link library-link" type="button" disabled={busy}
          onClick={() => selectLibrary(library.kb_id)}>
          <ResourceLabel type="library" className="resource-link" iconSize={14}>{names.kb(library.kb_id)}</ResourceLabel>
        </button>
        <small className="library-space-sub">
          <span className="count">{BACKEND[library.backend_id]}</span>
          <ResourceLabel type="space" className="resource-subtle" iconSize={12}>{names.space(library.space_id)}</ResourceLabel>
        </small>
      </div>
    ) },
    { title: '整库权限', render: (_, { library, user, actions }) => (
      <span className="abilities">{library.owner === user ? '管理知识库及全部内容' : actionLabels(actions)}</span>
    ) },
    { title: '知识角色与来源', width: '28%', render: (_, { grants }) => <Origins {...{ grants, names, roles }} /> },
    { title: '操作', width: 72, align: 'right', render: (_, row) => (
      <Button type="link" size="small" disabled={busy} onClick={() => setDetail(row)}>详情</Button>
    ) },
  ];
  if (data.directory_warning) return (
    <Panel title="成员权限汇总">
      <p className="inset">暂时无法核实组织成员。请选择具体知识库查看已有授权。</p>
    </Panel>
  );
  return (
    <Panel className="access-overview" title="成员权限汇总" count={total + ' 条'}
      tools={<Search label="搜索成员、库、空间或后端" value={search}
        onChange={(value) => { setSearch(value); setPage(1); }} />}
      footer={<span>每位成员在每个受管知识库中显示一条记录，单独设置的访问例外仍生效。点击库名管理授权。</span>}>
      <ManagementTable columns={columns} width={720} dataSource={rows}
        pagination={{ current: page, pageSize, total, onChange: setPage, showSizeChanger: false }}
        rowKey={({ user, library }) => JSON.stringify([user, library.kb_id])}
        empty={search ? '未找到匹配的权限记录' : '暂无已核实成员的整库权限'} />
      {detail && <Lookup {...props} initialUser={detail.user} library={detail.library}
        space={data.spaces.find((s) => s.space_id === detail.library.space_id)} close={() => setDetail(null)} />}
    </Panel>
  );
}
