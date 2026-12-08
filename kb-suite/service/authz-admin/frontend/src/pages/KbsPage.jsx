import { Alert, Badge, Button, Card, Collapse, Form, Modal, Select, Space, Spin, Table, Tag, Tooltip, Typography } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { apiFetch } from '../lib/api.js';
import {
  SHARE_PERMISSION_OPTIONS,
  countAccessByCategory,
  findCoveringAgentShares,
  formatSyncSummary,
  groupKbsByWorkspace,
  labelPermission,
  labelSharePermission,
  mergeAccessPrincipals,
} from '../lib/format.js';

export default function KbsPage({ state, loading, onRefresh, onManageWorkspace }) {
  const [selectedKbId, setSelectedKbId] = useState(null);
  const [accessData, setAccessData] = useState(null);
  const [accessLoading, setAccessLoading] = useState(false);
  const [accessError, setAccessError] = useState(null);
  const [feedback, setFeedback] = useState(null);
  const [addModalOpen, setAddModalOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [form] = Form.useForm();

  const workspacesById = useMemo(() => {
    const m = {};
    for (const ws of state?.workspaces || []) {
      m[ws.id] = ws.name || ws.id;
      if (ws.authz_id) m[ws.authz_id] = ws.name || ws.id;
    }
    return m;
  }, [state]);

  const usersById = useMemo(() => {
    const m = {};
    for (const u of state?.users || []) {
      const label = u.username || u.email || u.id;
      m[u.id] = label;
      if (u.authz_id) m[u.authz_id] = label;
    }
    return m;
  }, [state]);

  const spacesById = useMemo(() => {
    const m = {};
    for (const sp of state?.shared_spaces || []) m[sp.id] = sp.name || sp.id;
    return m;
  }, [state]);

  const selectedKb = useMemo(
    () => (state?.kbs || []).find((k) => k.id === selectedKbId) || null,
    [state, selectedKbId],
  );

  const selectedWorkspace = useMemo(
    () => (state?.workspaces || []).find((ws) => String(ws.id) === String(selectedKb?.workspace_id || '')) || null,
    [state, selectedKb],
  );

  const kbGroups = useMemo(
    () => groupKbsByWorkspace(state?.kbs || [], state?.workspaces || []),
    [state?.kbs, state?.workspaces],
  );

  const kbShares = useMemo(
    () => (state?.kb_shares || []).filter((sh) => sh.kb_id === selectedKbId),
    [state, selectedKbId],
  );

  const coveringAgentShares = useMemo(
    () => findCoveringAgentShares(selectedKb, state?.agent_shares || []),
    [selectedKb, state?.agent_shares],
  );

  const loadAccess = async (kb) => {
    if (!kb) return;
    setAccessLoading(true);
    setAccessError(null);
    try {
      const res = await apiFetch(`/api/kbs/${encodeURIComponent(kb.authz_id || kb.id)}/access`);
      setAccessData(res);
    } catch (err) {
      setAccessError(err.message);
      setAccessData(null);
    } finally {
      setAccessLoading(false);
    }
  };

  useEffect(() => {
    if (selectedKb) loadAccess(selectedKb);
  }, [selectedKb?.id, state?.at]);

  const showMutationResult = (changeText, res) => {
    const summary = formatSyncSummary(res.sync);
    if (res.audit_warning) {
      setFeedback({
        type: 'warning',
        message: changeText,
        description: `同步结果：${summary}；${res.audit_warning}`,
      });
    } else {
      setFeedback({
        type: 'success',
        message: changeText,
        description: `同步结果：${summary}`,
      });
    }
  };

  const handleAddShare = async () => {
    try {
      const values = await form.validateFields();
      const kbLabel = selectedKb.name || selectedKb.id;
      const spaceName = spacesById[values.space_id] || values.space_id;
      const permLabel = labelSharePermission(values.permission);
      Modal.confirm({
        title: '确认添加知识库共享',
        content: `将知识库「${kbLabel}」共享到空间「${spaceName}」，权限设为「${permLabel}」，并立即同步到权限服务？`,
        okText: '确认共享',
        cancelText: '取消',
        onOk: async () => {
          setSubmitting(true);
          try {
            const res = await apiFetch(`/api/kbs/${encodeURIComponent(selectedKb.id)}/shares`, {
              method: 'POST',
              body: { space_id: values.space_id, permission: values.permission },
            });
            showMutationResult(`已把 ${kbLabel} 共享到 ${spaceName}，权限：${permLabel}`, res);
            setAddModalOpen(false);
            form.resetFields();
            await onRefresh();
          } catch (err) {
            setFeedback({ type: 'error', message: '添加共享失败', description: err.message });
          } finally {
            setSubmitting(false);
          }
        },
      });
    } catch {
      // form validation
    }
  };

  const handleUpdateShare = (share, nextPermission) => {
    if (nextPermission === share.permission) return;
    const kbLabel = selectedKb.name || selectedKb.id;
    const spaceName = spacesById[share.space_id] || share.space_id;
    const fromLabel = labelSharePermission(share.permission);
    const toLabel = labelSharePermission(nextPermission);
    Modal.confirm({
      title: '确认修改共享权限',
      content: `将知识库「${kbLabel}」在共享空间「${spaceName}」的权限从「${fromLabel}」改为「${toLabel}」，并立即同步？`,
      okText: '确认修改',
      cancelText: '取消',
      onOk: async () => {
        try {
          const res = await apiFetch(
            `/api/kbs/${encodeURIComponent(selectedKb.id)}/shares/${encodeURIComponent(share.id)}`,
            { method: 'PUT', body: { permission: nextPermission } },
          );
          showMutationResult(`已把 ${kbLabel} 在 ${spaceName} 的共享权限从${fromLabel}改为${toLabel}`, res);
          await onRefresh();
        } catch (err) {
          setFeedback({ type: 'error', message: '修改共享权限失败', description: err.message });
        }
      },
    });
  };

  const handleRemoveShare = (share) => {
    const kbLabel = selectedKb.name || selectedKb.id;
    const spaceName = spacesById[share.space_id] || share.space_id;
    const permLabel = labelSharePermission(share.permission);
    Modal.confirm({
      title: '确认取消知识库共享',
      content: `将取消知识库「${kbLabel}」与共享空间「${spaceName}」的共享关系（当前权限：${permLabel}），并立即同步？`,
      okText: '确认取消共享',
      okButtonProps: { danger: true },
      cancelText: '返回',
      onOk: async () => {
        try {
          const res = await apiFetch(
            `/api/kbs/${encodeURIComponent(selectedKb.id)}/shares/${encodeURIComponent(share.id)}`,
            { method: 'DELETE' },
          );
          showMutationResult(`已取消 ${kbLabel} 在 ${spaceName} 的共享（原权限：${permLabel}）`, res);
          await onRefresh();
        } catch (err) {
          setFeedback({ type: 'error', message: '取消共享失败', description: err.message });
        }
      },
    });
  };

  const kbColumns = [
    {
      title: '知识库名称',
      key: 'name',
      render: (_, r) => (
        <div>
          <Typography.Text strong>{r.name || r.id}</Typography.Text>
          <div className="mono-id">{r.authz_id || r.id}</div>
        </div>
      ),
    },
    {
      title: '创建者',
      dataIndex: 'creator_id',
      key: 'creator_id',
      render: (uid) => (uid ? usersById[uid] || uid : '-'),
    },
    {
      title: '操作',
      key: 'action',
      render: (_, r) => (
        <Button size="small" type={selectedKbId === r.id ? 'primary' : 'default'} onClick={() => setSelectedKbId(r.id)}>
          查看权限与共享
        </Button>
      ),
    },
  ];

  const shareColumns = [
    {
      title: '共享空间',
      dataIndex: 'space_id',
      key: 'space_id',
      render: (id) => (
        <div>
          <div>{spacesById[id] || id}</div>
          <div className="mono-id">{id}</div>
        </div>
      ),
    },
    {
      title: '共享权限',
      dataIndex: 'permission',
      key: 'permission',
      render: (val, record) => (
        <Select
          size="small"
          value={val}
          options={SHARE_PERMISSION_OPTIONS}
          style={{ width: 120 }}
          onChange={(next) => handleUpdateShare(record, next)}
        />
      ),
    },
    {
      title: '操作',
      key: 'ops',
      render: (_, record) => (
        <Button size="small" danger onClick={() => handleRemoveShare(record)}>
          取消共享
        </Button>
      ),
    },
  ];

  const mergedPrincipals = useMemo(
    () =>
      mergeAccessPrincipals(accessData?.access?.principals || [], accessData?.links || [], {
        users: { ...usersById, ...(accessData?.names?.users || {}) },
        workspaces: { ...workspacesById, ...(accessData?.names?.workspaces || {}) },
        sharedSpaces: spacesById,
        kbShares,
      }),
    [accessData, usersById, workspacesById, spacesById, kbShares],
  );

  const accessCategoryCounts = useMemo(
    () => countAccessByCategory(mergedPrincipals),
    [mergedPrincipals],
  );

  const accessColumns = [
    {
      title: '用户 / 主体',
      key: 'person',
      render: (_, r) => (
        <div>
          <Typography.Text strong>{r.displayLabel}</Typography.Text>
          {r.subtitle && <div className="mono-id">{r.subtitle}</div>}
        </div>
      ),
    },
    {
      title: '角色',
      key: 'roles',
      render: (_, r) => (
        <Space wrap>
          {r.roleLabels.map((rl) => (
            <Tag key={rl} color="blue">
              {rl}
            </Tag>
          ))}
        </Space>
      ),
    },
    {
      title: '最终权限',
      key: 'permissions',
      render: (_, r) => (
        <Space wrap>
          {r.permissions.map((p) => (
            <Tooltip key={p} title={p}>
              <Tag>{labelPermission(p)}</Tag>
            </Tooltip>
          ))}
        </Space>
      ),
    },
  ];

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
        title={`知识库列表（${state?.kbs?.length ?? 0}）`}
        extra={
          <Button onClick={onRefresh} loading={loading}>
            刷新
          </Button>
        }
      >
        {loading && kbGroups.length === 0 ? (
          <div style={{ padding: '24px 0', textAlign: 'center' }}>
            <Spin />
          </div>
        ) : kbGroups.length > 0 ? (
          <Collapse
            key={kbGroups.map((g) => g.workspaceId).join(',')}
            defaultActiveKey={kbGroups.map((g) => g.workspaceId)}
            items={kbGroups.map((group) => ({
              key: group.workspaceId,
              label: (
                <Space size={8} wrap>
                  <Typography.Text strong>{group.workspaceName}</Typography.Text>
                  <Tag>{group.kbs.length} 个库</Tag>
                </Space>
              ),
              children: (
                <Table
                  rowKey="id"
                  columns={kbColumns}
                  dataSource={group.kbs}
                  size="small"
                  pagination={false}
                />
              ),
            }))}
          />
        ) : (
          <Alert type="info" showIcon message="暂无知识库数据。" />
        )}
      </Card>

      {selectedKb && (
        <>
          <Card title={`「${selectedKb.name}」的权限来源`}>
            <div className="source-section-list">
              <div className="source-section">
                <div className="source-section-header">
                  <Space size={8} wrap>
                    <Typography.Text strong>工作空间角色</Typography.Text>
                    <Badge count={accessCategoryCounts.workspace_role} showZero color="#1677ff" title="该来源带来的访问人数" />
                  </Space>
                  {onManageWorkspace && (
                    <Button
                      size="small"
                      onClick={() => onManageWorkspace(selectedKb.workspace_id)}
                    >
                      去管理成员
                    </Button>
                  )}
                </div>
                <div className="source-section-body">
                  <div>
                    所属工作空间：
                    <Typography.Text strong>
                      {selectedWorkspace?.name || workspacesById[selectedKb.workspace_id] || selectedKb.workspace_id || '-'}
                    </Typography.Text>
                    {selectedWorkspace && (
                      <Typography.Text type="secondary" style={{ marginLeft: 8 }}>
                        共 {(selectedWorkspace.members || []).length} 名成员
                      </Typography.Text>
                    )}
                  </div>
                  <Typography.Text type="secondary">
                    该工作空间的成员按角色继承权限：所有者、管理员可管理工作空间内全部知识库；编辑可查看、检索、下载空间内知识库，并读写管理自己创建的知识库；访客可只读查看和检索。
                  </Typography.Text>
                </div>
              </div>

              <div className="source-section">
                <div className="source-section-header">
                  <Space size={8} wrap>
                    <Typography.Text strong>创建者</Typography.Text>
                    <Badge count={accessCategoryCounts.kb_creator} showZero color="#1677ff" title="该来源带来的访问人数" />
                  </Space>
                </div>
                <div className="source-section-body">
                  <div>
                    创建者：
                    <Typography.Text strong>
                      {selectedKb.creator_id ? (usersById[selectedKb.creator_id] || selectedKb.creator_id) : '未知'}
                    </Typography.Text>
                  </div>
                  <Typography.Text type="secondary">
                    创建者是编辑及以上角色时，可以写、改配置、删除、共享自己建的库；由 WeKnora 自动认定，不能在这里改。
                  </Typography.Text>
                </div>
              </div>

              <div className="source-section">
                <div className="source-section-header">
                  <Space size={8} wrap>
                    <Typography.Text strong>库共享</Typography.Text>
                    <Badge count={accessCategoryCounts.kb_share} showZero color="#1677ff" title="该来源带来的访问人数" />
                  </Space>
                  <Button size="small" type="primary" onClick={() => setAddModalOpen(true)}>
                    添加到共享空间
                  </Button>
                </div>
                <div className="source-section-body">
                  <Typography.Text type="secondary">
                    共享到共享空间后，空间里其他工作空间的成员按 共享权限、工作空间在共享空间的角色、成员自己的角色 三者取较低的那个获得权限。
                  </Typography.Text>
                  <Table
                    rowKey="id"
                    columns={shareColumns}
                    dataSource={kbShares}
                    size="small"
                    pagination={false}
                    locale={{ emptyText: '该知识库尚未共享到任何共享空间' }}
                  />
                </div>
              </div>

              <div className="source-section">
                <div className="source-section-header">
                  <Space size={8} wrap>
                    <Typography.Text strong>共享智能体</Typography.Text>
                    <Badge count={accessCategoryCounts.agent_share} showZero color="#1677ff" title="该来源带来的访问人数" />
                  </Space>
                </div>
                <div className="source-section-body">
                  <Typography.Text type="secondary">
                    共享空间里各工作空间的所有成员，不管什么角色，都能只读查看和检索这些库；只能在 WeKnora 里修改。
                  </Typography.Text>
                  {coveringAgentShares.length > 0 ? (
                    <Space direction="vertical" size={6} style={{ width: '100%' }}>
                      {coveringAgentShares.map((sh) => (
                        <div key={sh.id} className="agent-share-item">
                          <Space wrap size={8}>
                            <Typography.Text strong>{sh.agent_name || sh.agent_id}</Typography.Text>
                            <Tag>{sh.kb_selection_mode === 'all' ? '全部知识库模式' : '指定知识库模式'}</Tag>
                            <Typography.Text type="secondary">
                              共享空间：{spacesById[sh.space_id] || sh.space_id}
                            </Typography.Text>
                          </Space>
                        </div>
                      ))}
                    </Space>
                  ) : (
                    <Typography.Text type="secondary">无</Typography.Text>
                  )}
                </div>
              </div>
            </div>
          </Card>

          <Card
            title={`谁能访问「${selectedKb.name}」（共 ${mergedPrincipals.length} 人/主体）`}
            extra={
              <Button size="small" onClick={() => loadAccess(selectedKb)} loading={accessLoading}>
                刷新
              </Button>
            }
          >
            {accessError && <Alert type="error" showIcon message={accessError} style={{ marginBottom: 12 }} />}
            {(accessData?.access?.notes || []).map((note, idx) => (
              <Alert key={idx} type="info" showIcon message={note} style={{ marginBottom: 12 }} />
            ))}
            <Table
              rowKey="key"
              loading={accessLoading}
              size="small"
              pagination={false}
              dataSource={mergedPrincipals}
              columns={accessColumns}
              locale={{ emptyText: '暂无可访问主体' }}
              expandable={{
                expandedRowRender: (record) => (
                  <Table
                    rowKey="grantId"
                    size="small"
                    pagination={false}
                    dataSource={record.grants}
                    columns={[
                      { title: '角色', dataIndex: 'roleLabel', key: 'roleLabel' },
                      { title: '授权来源', dataIndex: 'sourceText', key: 'sourceText' },
                      {
                        title: '对应权限',
                        dataIndex: 'permissions',
                        key: 'permissions',
                        render: (perms) => (
                          <Space wrap>
                            {(perms || []).map((p) => (
                              <Tooltip key={p} title={p}>
                                <Tag>{labelPermission(p)}</Tag>
                              </Tooltip>
                            ))}
                          </Space>
                        ),
                      },
                    ]}
                  />
                ),
              }}
            />
          </Card>
        </>
      )}

      <Modal
        title={`共享知识库「${selectedKb?.name || ''}」`}
        open={addModalOpen}
        onOk={handleAddShare}
        onCancel={() => setAddModalOpen(false)}
        confirmLoading={submitting}
        okText="下一步确认"
        cancelText="取消"
      >
        <Form form={form} layout="vertical" initialValues={{ permission: 'viewer' }}>
          <Form.Item name="space_id" label="目标共享空间" rules={[{ required: true, message: '请选择共享空间' }]}>
            <Select
              placeholder="选择共享空间"
              options={(state?.shared_spaces || []).map((sp) => ({
                value: sp.id,
                label: `${sp.name || sp.id} (${sp.id})`,
              }))}
            />
          </Form.Item>
          <Form.Item name="permission" label="共享权限" rules={[{ required: true, message: '请选择权限' }]}>
            <Select options={SHARE_PERMISSION_OPTIONS} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}
