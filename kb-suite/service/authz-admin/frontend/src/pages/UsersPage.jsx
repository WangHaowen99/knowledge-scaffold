import { Alert, Button, Card, Collapse, Drawer, Form, Input, Modal, Select, Space, Spin, Steps, Table, Tabs, Tag, Tooltip, Typography } from 'antd';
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

export default function UsersPage({ state, refreshKey, currentUsername }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [feedback, setFeedback] = useState(null);
  const [syncingPlatform, setSyncingPlatform] = useState(false);
  const [manualUsername, setManualUsername] = useState('');
  const [selectedUser, setSelectedUser] = useState(null);
  const [matrix, setMatrix] = useState(null);
  const [matrixLoading, setMatrixLoading] = useState(false);

  const [createOpen, setCreateOpen] = useState(false);
  const [createSubmitting, setCreateSubmitting] = useState(false);
  const [createForm] = Form.useForm();

  const [editUser, setEditUser] = useState(null);
  const [editSubmitting, setEditSubmitting] = useState(false);
  const [editForm] = Form.useForm();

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

  const handleSyncPlatformUsers = async () => {
    setSyncingPlatform(true);
    try {
      const res = await apiFetch('/api/sync/platform-users', { method: 'POST' });
      const d = res.delta || {};
      setFeedback({
        type: 'success',
        message: '已触发平台账号同步',
        description: `新增 ${d.added ?? 0}，更新 ${d.updated ?? 0}，删除 ${d.deleted ?? 0}`,
      });
      await loadUsers();
    } catch (err) {
      setFeedback({ type: 'error', message: '同步平台账号失败', description: err.message });
    } finally {
      setSyncingPlatform(false);
    }
  };

  const handleCreateUser = async () => {
    try {
      const values = await createForm.validateFields();
      setCreateSubmitting(true);
      const res = await apiFetch('/api/users', {
        method: 'POST',
        body: {
          username: values.username.trim(),
          password: values.password,
          role: values.role || 'user',
          email: (values.email || '').trim(),
        },
      });
      setCreateOpen(false);
      createForm.resetFields();
      const syncHint = res.platform_sync?.ok === false ? '（权限服务同步稍后由后台补齐）' : '，并已同步到权限服务';
      setFeedback({
        type: 'success',
        message: `已创建平台用户「${res.user?.username || values.username.trim()}」`,
        description: `角色：${values.role === 'admin' ? '管理员' : '普通用户'}${syncHint}`,
      });
      await loadUsers();
    } catch (err) {
      if (err?.errorFields) return;
      setFeedback({ type: 'error', message: '创建用户失败', description: err.message });
    } finally {
      setCreateSubmitting(false);
    }
  };

  const openEditModal = (record) => {
    setEditUser(record);
    editForm.setFieldsValue({
      role: record.role || 'user',
      email: record.email || '',
      password: '',
    });
  };

  const handleEditUser = async () => {
    if (!editUser) return;
    try {
      const values = await editForm.validateFields();
      const body = {
        role: values.role,
        email: (values.email || '').trim(),
      };
      if (values.password) {
        body.password = values.password;
      }
      setEditSubmitting(true);
      const res = await apiFetch(`/api/users/${encodeURIComponent(editUser.username)}`, {
        method: 'PUT',
        body,
      });
      setEditUser(null);
      editForm.resetFields();
      const syncHint = res.platform_sync?.ok === false ? '（权限服务同步稍后由后台补齐）' : '，并已同步到权限服务';
      setFeedback({
        type: 'success',
        message: `已更新平台用户「${editUser.username}」`,
        description: `${values.password ? '已重设密码并更新资料' : '已更新角色与邮箱'}${syncHint}`,
      });
      await loadUsers();
    } catch (err) {
      if (err?.errorFields) return;
      setFeedback({ type: 'error', message: '更新用户失败', description: err.message });
    } finally {
      setEditSubmitting(false);
    }
  };

  const handleDeleteUser = (record) => {
    Modal.confirm({
      title: `确认删除用户「${record.username}」`,
      content: '删除后该账号将无法登录平台，已关联的权限也会在同步后失效。确认继续？',
      okText: '确认删除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          await apiFetch(`/api/users/${encodeURIComponent(record.username)}`, { method: 'DELETE' });
          setFeedback({
            type: 'success',
            message: `已删除平台用户「${record.username}」`,
            description: '账号已从平台移除并触发权限服务同步',
          });
          if (selectedUser === record.username) {
            setSelectedUser(null);
            setMatrix(null);
          }
          await loadUsers();
        } catch (err) {
          setFeedback({ type: 'error', message: '删除用户失败', description: err.message });
        }
      },
    });
  };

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
      render: (_, record) => {
        const isSelf = currentUsername && record.username === currentUsername;
        return (
          <Space size={6} wrap>
            <Button
              size="small"
              type={selectedUser === record.username ? 'primary' : 'default'}
              onClick={() => loadMatrix(record.username)}
            >
              查看权限矩阵
            </Button>
            {!record.from_links_only && (
              <>
                <Button size="small" onClick={() => openEditModal(record)}>
                  编辑
                </Button>
                <Tooltip title={isSelf ? '不能删除当前登录的管理员账号' : ''}>
                  <Button size="small" danger disabled={isSelf} onClick={() => handleDeleteUser(record)}>
                    删除
                  </Button>
                </Tooltip>
              </>
            )}
          </Space>
        );
      },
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
      {feedback && (
        <Alert
          type={feedback.type}
          showIcon
          closable
          message={feedback.message}
          description={feedback.description}
          onClose={() => setFeedback(null)}
        />
      )}

      <Card
        title="用户列表与关联状态"
        extra={
          <Space wrap>
            <Input.Search
              placeholder="手动输入平台用户名查矩阵"
              value={manualUsername}
              onChange={(e) => setManualUsername(e.target.value)}
              onSearch={(val) => {
                const trimmed = val.trim();
                if (trimmed) loadMatrix(trimmed);
              }}
              enterButton="查询矩阵"
              style={{ width: 260 }}
            />
            <Button onClick={handleSyncPlatformUsers} loading={syncingPlatform}>
              同步平台账号
            </Button>
            <Button onClick={loadUsers} loading={loading}>
              刷新
            </Button>
            <Button type="primary" onClick={() => setCreateOpen(true)}>
              新建用户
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

      <Modal
        title="新建平台用户"
        open={createOpen}
        onOk={handleCreateUser}
        onCancel={() => {
          setCreateOpen(false);
          createForm.resetFields();
        }}
        confirmLoading={createSubmitting}
        okText="创建"
        cancelText="取消"
      >
        <Form form={createForm} layout="vertical" initialValues={{ role: 'user' }}>
          <Form.Item
            name="username"
            label="用户名"
            rules={[
              { required: true, message: '请输入用户名' },
              { pattern: /^[a-zA-Z0-9_-]{3,32}$/, message: '3-32 位字母、数字、下划线或短横线' },
            ]}
          >
            <Input placeholder="例如 alice" autoComplete="off" />
          </Form.Item>
          <Form.Item
            name="password"
            label="初始密码"
            rules={[
              { required: true, message: '请输入初始密码' },
              { min: 8, message: '密码至少 8 位' },
            ]}
          >
            <Input.Password placeholder="至少 8 位" autoComplete="new-password" />
          </Form.Item>
          <Form.Item name="role" label="角色" rules={[{ required: true }]}>
            <Select
              options={[
                { value: 'user', label: '普通用户（user）' },
                { value: 'admin', label: '管理员（admin）' },
              ]}
            />
          </Form.Item>
          <Form.Item
            name="email"
            label="邮箱（选填）"
            extra="填写与 WeKnora 相同的邮箱可自动关联知识库权限"
          >
            <Input placeholder="name@example.com" autoComplete="off" />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={editUser ? `编辑用户「${editUser.username}」` : '编辑用户'}
        open={Boolean(editUser)}
        onOk={handleEditUser}
        onCancel={() => {
          setEditUser(null);
          editForm.resetFields();
        }}
        confirmLoading={editSubmitting}
        okText="保存"
        cancelText="取消"
      >
        <Form form={editForm} layout="vertical">
          <Form.Item name="role" label="角色" rules={[{ required: true }]}>
            <Select
              disabled={Boolean(editUser && currentUsername && editUser.username === currentUsername)}
              options={[
                { value: 'user', label: '普通用户（user）' },
                { value: 'admin', label: '管理员（admin）' },
              ]}
            />
          </Form.Item>
          <Form.Item name="email" label="邮箱（选填）">
            <Input placeholder="留空表示清空邮箱" autoComplete="off" />
          </Form.Item>
          <Form.Item
            name="password"
            label="重设密码（留空则不修改）"
            rules={[
              {
                validator: (_, value) =>
                  !value || value.length >= 8 ? Promise.resolve() : Promise.reject(new Error('新密码至少 8 位')),
              },
            ]}
          >
            <Input.Password placeholder="输入新密码以重设（至少 8 位）" autoComplete="new-password" />
          </Form.Item>
        </Form>
      </Modal>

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
