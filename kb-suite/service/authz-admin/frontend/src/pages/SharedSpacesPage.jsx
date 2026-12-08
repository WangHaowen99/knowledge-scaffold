import { Button, Card, Space, Table, Tag, Typography } from 'antd';
import { useMemo } from 'react';
import { labelSharePermission } from '../lib/format.js';

export default function SharedSpacesPage({ state, loading, onRefresh }) {
  const workspacesById = useMemo(() => {
    const m = {};
    for (const ws of state?.workspaces || []) m[ws.id] = ws.name || ws.id;
    return m;
  }, [state]);

  const kbsById = useMemo(() => {
    const m = {};
    for (const kb of state?.kbs || []) m[kb.id] = kb.name || kb.id;
    return m;
  }, [state]);

  const rows = useMemo(() => {
    const kbSharesBySpace = {};
    for (const sh of state?.kb_shares || []) {
      kbSharesBySpace[sh.space_id] = kbSharesBySpace[sh.space_id] || [];
      kbSharesBySpace[sh.space_id].push(sh);
    }
    const agentSharesBySpace = {};
    for (const sh of state?.agent_shares || []) {
      agentSharesBySpace[sh.space_id] = agentSharesBySpace[sh.space_id] || [];
      agentSharesBySpace[sh.space_id].push(sh);
    }
    return (state?.shared_spaces || []).map((sp) => ({
      ...sp,
      kb_shares: kbSharesBySpace[sp.id] || [],
      agent_shares: agentSharesBySpace[sp.id] || [],
    }));
  }, [state]);

  const columns = [
    {
      title: '共享空间',
      key: 'name',
      render: (_, r) => (
        <div>
          <Typography.Text strong>{r.name || r.id}</Typography.Text>
          <div className="mono-id">{r.id}</div>
        </div>
      ),
    },
    {
      title: '成员工作空间及角色',
      key: 'workspaces',
      render: (_, r) =>
        r.workspaces?.length ? (
          <Space wrap>
            {r.workspaces.map((w) => (
              <Tag key={`${w.workspace_id}-${w.role}`} color="blue">
                {workspacesById[w.workspace_id] || w.workspace_id}（{labelSharePermission(w.role)}）
              </Tag>
            ))}
          </Space>
        ) : (
          '-'
        ),
    },
    {
      title: '共享进来的知识库',
      key: 'kb_shares',
      render: (_, r) =>
        r.kb_shares.length ? (
          <Space wrap>
            {r.kb_shares.map((sh) => (
              <Tag key={sh.id} color="green">
                {kbsById[sh.kb_id] || sh.kb_id} · {labelSharePermission(sh.permission)}
              </Tag>
            ))}
          </Space>
        ) : (
          <Typography.Text type="secondary">无</Typography.Text>
        ),
    },
    {
      title: '共享进来的智能体',
      key: 'agent_shares',
      render: (_, r) =>
        r.agent_shares.length ? (
          <Space wrap>
            {r.agent_shares.map((sh) => (
              <Tag key={sh.id} color="purple">
                {sh.agent_name || sh.agent_id}（{labelSharePermission(sh.permission)}）
              </Tag>
            ))}
          </Space>
        ) : (
          <Typography.Text type="secondary">无</Typography.Text>
        ),
    },
  ];

  return (
    <Card
      title={`共享空间（只读，共 ${rows.length} 个）`}
      extra={
        <Button onClick={onRefresh} loading={loading}>
          刷新
        </Button>
      }
    >
      <Table rowKey="id" loading={loading} columns={columns} dataSource={rows} size="small" pagination={{ pageSize: 10 }} />
    </Card>
  );
}
