import { Alert, Button, Card, Collapse, Drawer, Input, Space, Spin, Steps, Table, Tabs, Tag, Tooltip, Typography } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { apiFetch } from '../lib/api.js';
import {
  formatExplainStep,
  groupMatrixByWorkspace,
  labelGrantRole,
  labelMemberStatus,
  labelPermission,
  resolveUserWorkspaceRoles,
  sortPermissions,
} from '../lib/format.js';

export default function UsersPage({ state, refreshKey }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [manualUsername, setManualUsername] = useState('');
  const [selectedUser, setSelectedUser] = useState(null);
  const [matrix, setMatrix] = useState(null);
  const [matrixLoading, setMatrixLoading] = useState(false);

  const [explainOpen, setExplainOpen] = useState(false);
  const [explainLoading, setExplainLoading] = useState(false);
  const [explainData, setExplainData] = useState(null);
  const [explainError, setExplainError] = useState(null);
  const [explainTitle, setExplainTitle] = useState('权限推导路径');

  const loadUsers = async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch('/api/users');
      setData(res);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadUsers();
  }, [refreshKey]);

  const loadMatrix = async (username) => {
    if (!username) return;
    setSelectedUser(username);
    setMatrixLoading(true);
    try {
      const res = await apiFetch(`/api/users/${encodeURIComponent(username)}/matrix`);
      setMatrix(res);
    } catch (err) {
      setMatrix({ configured: true, username, actions: [], rows: [], error: err.message });
    } finally {
      setMatrixLoading(false);
    }
  };

  const openExplain = async (username, row, action) => {
    const actionLabel = labelPermission(action.id) || action.label;
    setExplainTitle(`${username} → ${row.kb_name}（${actionLabel}）`);
    setExplainOpen(true);
    setExplainLoading(true);
    setExplainError(null);
    setExplainData(null);
    try {
      const res = await apiFetch('/api/explain', {
        params: {
          subject: `user:${username}`,
          resource: `kb:${row.kb_authz_id}`,
          action: action.id,
        },
      });
      setExplainData(res);
    } catch (err) {
      setExplainError(err.message);
    } finally {
      setExplainLoading(false);
    }
  };

  const platformColumns = [
    {
      title: '平台用户名',
      dataIndex: 'username',
      key: 'username',
      render: (val, record) => (
        <Space>
          <Typography.Text strong>{val}</Typography.Text>
          {record.role === 'admin' && <Tag color="blue">管理员</Tag>}
          {record.from_links_only && <Tag>来自关联</Tag>}
        </Space>
      ),
    },
    { title: '邮箱', dataIndex: 'email', key: 'email', render: (v) => v || '-' },
    {
      title: '关联状态',
      key: 'links',
      render: (_, record) =>
        record.links?.length ? (
          <Space wrap>
            {record.links.map((l) => (
              <Tag key={l.id} color="success">
                {l.external_user}
              </Tag>
            ))}
          </Space>
        ) : (
          <Tag color="default">未关联</Tag>
        ),
    },
    {
      title: '操作',
      key: 'action',
      render: (_, record) => (
        <Button size="small" type={selectedUser === record.username ? 'primary' : 'default'} onClick={() => loadMatrix(record.username)}>
          查看权限矩阵
        </Button>
      ),
    },
  ];

  const wkColumns = [
    {
      title: 'WeKnora 用户',
      key: 'username',
      render: (_, record) => (
        <div>
          <div>{record.username || '-'}</div>
          <div className="mono-id">{record.id}</div>
        </div>
      ),
    },
    { title: '邮箱', dataIndex: 'email', key: 'email', render: (v) => v || '-' },
    {
      title: '状态',
      key: 'active',
      render: (_, record) => {
        const st = labelMemberStatus(record);
        return <Tag color={st.color}>{st.text}</Tag>;
      },
    },
    {
      title: '已关联平台账号',
      key: 'links',
      render: (_, record) =>
        record.links?.length ? (
          <Space wrap>
            {record.links.map((l) => (
              <Tag key={l.id} color="blue">
                {l.platform_user}（{l.method === 'manual' ? '手动' : '自动'}）
              </Tag>
            ))}
          </Space>
        ) : (
          <Tag color="default">未关联</Tag>
        ),
    },
  ];

  const matrixColumns = [
    {
      title: '知识库',
      key: 'kb',
      fixed: 'left',
      render: (_, row) => (
        <div>
          <div>{row.kb_name}</div>
          <div className="mono-id">{row.kb_authz_id}</div>
        </div>
      ),
    },
    ...(matrix?.actions || []).map((act) => ({
      title: (
        <Tooltip title={act.id}>
          <span>{labelPermission(act.id) || act.label}</span>
        </Tooltip>
      ),
      key: act.id,
      align: 'center',
      render: (_, row) => {
        const allowed = Boolean(row.decisions?.[act.id]);
        return (
          <button
            type="button"
            className="matrix-cell-btn"
            onClick={() => openExplain(selectedUser, row, act)}
            title="点击查看权限推导路径"
          >
            {allowed ? <Tag color="success">允许</Tag> : <Tag color="default">拒绝</Tag>}
          </button>
        );
      },
    })),
  ];

  const workspaceRoles = useMemo(() => {
    const fromState = resolveUserWorkspaceRoles(selectedUser, state, data?.links || []);
    return { ...fromState, ...(matrix?.workspace_roles || {}) };
  }, [selectedUser, state, data?.links, matrix?.workspace_roles]);

  const matrixGroups = useMemo(
    () =>
      groupMatrixByWorkspace(matrix?.rows || [], {
        workspaces: state?.workspaces || [],
        workspaceRoles,
      }),
    [matrix?.rows, state?.workspaces, workspaceRoles],
  );

  return (
    <div className="section-stack">
      <Card
        title="用户列表与关联状态"
        extra={
          <Space>
            <Input.Search
              placeholder="手动输入平台用户名查矩阵"
              value={manualUsername}
              onChange={(e) => setManualUsername(e.target.value)}
              onSearch={(val) => {
                const trimmed = val.trim();
                if (trimmed) loadMatrix(trimmed);
              }}
              enterButton="查询矩阵"
              style={{ width: 280 }}
            />
            <Button onClick={loadUsers} loading={loading}>
              刷新
            </Button>
          </Space>
        }
      >
        {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}
        {data?.platform_users_note && (
          <Alert type="info" showIcon message={data.platform_users_note} style={{ marginBottom: 12 }} />
        )}
        {data?.state_error && <Alert type="warning" showIcon message={data.state_error} style={{ marginBottom: 12 }} />}
        <Tabs
          items={[
            {
              key: 'platform',
              label: `平台用户（${data?.platform_users?.length ?? 0}）`,
              children: (
                <Table
                  rowKey="username"
                  loading={loading}
                  columns={platformColumns}
                  dataSource={data?.platform_users || []}
                  size="small"
                  pagination={{ pageSize: 10 }}
                />
              ),
            },
            {
              key: 'weknora',
              label: `WeKnora 用户（${data?.weknora_users?.length ?? 0}）`,
              children: (
                <Table
                  rowKey="id"
                  loading={loading}
                  columns={wkColumns}
                  dataSource={data?.weknora_users || []}
                  size="small"
                  pagination={{ pageSize: 10 }}
                />
              ),
            },
          ]}
        />
      </Card>

      {selectedUser && (
        <Card
          title={`用户「${selectedUser}」的知识库权限矩阵（点击任意单元格查看推导路径）`}
          extra={
            <Button size="small" onClick={() => loadMatrix(selectedUser)} loading={matrixLoading}>
              刷新矩阵
            </Button>
          }
        >
          {matrix?.error && <Alert type="error" showIcon message={matrix.error} style={{ marginBottom: 12 }} />}
          {matrixLoading ? (
            <div style={{ padding: '24px 0', textAlign: 'center' }}>
              <Spin />
            </div>
          ) : matrixGroups.length > 0 ? (
            <Collapse
              key={`${selectedUser}:${matrixGroups.map((g) => g.workspaceId).join(',')}`}
              defaultActiveKey={matrixGroups.map((g) => g.workspaceId)}
              items={matrixGroups.map((group) => ({
                key: group.workspaceId,
                label: (
                  <Space size={8} wrap>
                    <Typography.Text strong>
                      {group.workspaceName} · {group.roleStatus}
                    </Typography.Text>
                    <Tag>{group.rows.length} 个库</Tag>
                  </Space>
                ),
                children: (
                  <Table
                    rowKey="kb_authz_id"
                    columns={matrixColumns}
                    dataSource={group.rows}
                    size="small"
                    scroll={{ x: 'max-content' }}
                    pagination={false}
                  />
                ),
              }))}
            />
          ) : (
            <Alert type="info" showIcon message="暂无可展示的知识库权限记录。" />
          )}
        </Card>
      )}

      <Drawer title={explainTitle} open={explainOpen} onClose={() => setExplainOpen(false)} width={560}>
        {explainLoading && <Spin />}
        {explainError && <Alert type="error" showIcon message={explainError} />}
        {explainData?.explain && (
          <div className="section-stack">
            <div>
              <Typography.Text strong>判定结果：</Typography.Text>
              {explainData.explain.allowed === true ? (
                <Tag color="success">允许</Tag>
              ) : explainData.explain.allowed === false ? (
                <Tag color="error">拒绝</Tag>
              ) : (
                <Tag>未指定动作</Tag>
              )}
            </div>
            {(explainData.explain.notes || []).map((note, idx) => (
              <Alert key={idx} type="info" showIcon message={note} />
            ))}
            {explainData.explain.paths?.length ? (
              explainData.explain.paths.map((path, idx) => (
                <Card
                  key={path.grant_id || idx}
                  size="small"
                  title={`推导路径 #${idx + 1}（角色：${labelGrantRole(path.role, path.role_name)}）`}
                >
                  <Steps
                    direction="vertical"
                    size="small"
                    current={(path.steps || []).length}
                    items={(path.steps || []).map((step) => formatExplainStep(step, explainData.names))}
                  />
                  <div style={{ marginTop: 8 }}>
                    <Typography.Text type="secondary">包含权限：</Typography.Text>
                    <Space wrap>
                      {sortPermissions(path.permissions || []).map((p) => (
                        <Tooltip key={p} title={p}>
                          <Tag>{labelPermission(p)}</Tag>
                        </Tooltip>
                      ))}
                    </Space>
                  </div>
                </Card>
              ))
            ) : (
              <Alert type="warning" showIcon message="没有匹配到任何授权路径，因此该操作被拒绝。" />
            )}
          </div>
        )}
      </Drawer>
    </div>
  );
}
