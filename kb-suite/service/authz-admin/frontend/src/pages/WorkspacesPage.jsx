import { Alert, Button, Card, Form, Modal, Select, Table, Tag, Typography } from 'antd';
import { useMemo, useState } from 'react';
import { apiFetch } from '../lib/api.js';
import {
  EDITABLE_MEMBER_ROLES,
  MEMBER_ROLE_LABELS,
  formatSyncSummary,
  labelMemberRole,
  labelMemberStatus,
} from '../lib/format.js';

export default function WorkspacesPage({ state, loading, onRefresh, selectedWsId: controlledWsId, onSelectWs }) {
  const [localWsId, setLocalWsId] = useState(null);
  const selectedWsId = onSelectWs ? controlledWsId : localWsId;
  const setSelectedWsId = onSelectWs || setLocalWsId;
  const [addModalOpen, setAddModalOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [feedback, setFeedback] = useState(null);
  const [form] = Form.useForm();

  const selectedWs = useMemo(
    () => (state?.workspaces || []).find((w) => w.id === selectedWsId) || null,
    [state, selectedWsId],
  );

  const memberIds = useMemo(
    () => new Set((selectedWs?.members || []).map((m) => m.user_id)),
    [selectedWs],
  );

  const candidateUsers = useMemo(
    () => (state?.users || []).filter((u) => !memberIds.has(u.id)),
    [state, memberIds],
  );

  const showResult = (changeText, res) => {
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

  const handleAddMember = async () => {
    try {
      const values = await form.validateFields();
      const targetUser = (state?.users || []).find((u) => u.id === values.user_id);
      const userLabel = targetUser ? `${targetUser.username || targetUser.email || targetUser.id}` : values.user_id;
      const wsLabel = selectedWs.name || selectedWs.id;
      const roleLabel = labelMemberRole(values.role);
      Modal.confirm({
        title: '确认添加工作空间成员',
        content: `将用户「${userLabel}」加入工作空间「${wsLabel}」，角色设为「${roleLabel}」，并立即同步到权限服务？`,
        okText: '确认添加',
        cancelText: '取消',
        onOk: async () => {
          setSubmitting(true);
          try {
            const res = await apiFetch(
              `/api/workspaces/${encodeURIComponent(selectedWs.id)}/members`,
              { method: 'POST', body: { user_id: values.user_id, role: values.role } },
            );
            showResult(`已向 ${wsLabel} 添加 ${userLabel}，角色：${roleLabel}`, res);
            setAddModalOpen(false);
            form.resetFields();
            await onRefresh();
          } catch (err) {
            setFeedback({ type: 'error', message: '添加成员失败', description: err.message });
          } finally {
            setSubmitting(false);
          }
        },
      });
    } catch {
      // validation
    }
  };

  const handleRoleChange = (member, nextRole) => {
    if (nextRole === member.role) return;
    const userLabel = member.username || member.email || member.user_id;
    const wsLabel = selectedWs.name || selectedWs.id;
    const fromLabel = labelMemberRole(member.role);
    const toLabel = labelMemberRole(nextRole);
    Modal.confirm({
      title: '确认修改成员角色',
      content: `将工作空间「${wsLabel}」中用户「${userLabel}」的角色从「${fromLabel}」改为「${toLabel}」，并立即同步？`,
      okText: '确认修改',
      cancelText: '取消',
      onOk: async () => {
        try {
          const res = await apiFetch(
            `/api/workspaces/${encodeURIComponent(selectedWs.id)}/members/${encodeURIComponent(member.user_id)}`,
            { method: 'PUT', body: { role: nextRole } },
          );
          showResult(`已把 ${wsLabel} 中 ${userLabel} 的角色从${fromLabel}改为${toLabel}`, res);
          await onRefresh();
        } catch (err) {
          setFeedback({ type: 'error', message: '修改角色失败', description: err.message });
        }
      },
    });
  };

  const handleRemoveMember = (member) => {
    const userLabel = member.username || member.email || member.user_id;
    const wsLabel = selectedWs.name || selectedWs.id;
    const currentRoleLabel = labelMemberRole(member.role);
    Modal.confirm({
      title: '确认移出成员',
      content: `将用户「${userLabel}」（当前角色：${currentRoleLabel}）移出工作空间「${wsLabel}」，并立即同步？`,
      okText: '确认移出',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          const res = await apiFetch(
            `/api/workspaces/${encodeURIComponent(selectedWs.id)}/members/${encodeURIComponent(member.user_id)}`,
            { method: 'DELETE' },
          );
          showResult(`已从 ${wsLabel} 移出 ${userLabel}（原角色：${currentRoleLabel}）`, res);
          await onRefresh();
        } catch (err) {
          setFeedback({ type: 'error', message: '移出成员失败', description: err.message });
        }
      },
    });
  };

  const wsColumns = [
    {
      title: '工作空间',
      key: 'name',
      render: (_, r) => (
        <div>
          <Typography.Text strong>{r.name || `工作空间 ${r.id}`}</Typography.Text>
          <div className="mono-id">ID: {r.id} · {r.authz_id}</div>
        </div>
      ),
    },
    {
      title: '成员数',
      key: 'count',
      render: (_, r) => (r.members || []).length,
    },
    {
      title: '操作',
      key: 'op',
      render: (_, r) => (
        <Button size="small" type={selectedWsId === r.id ? 'primary' : 'default'} onClick={() => setSelectedWsId(r.id)}>
          管理成员
        </Button>
      ),
    },
  ];

  const memberColumns = [
    {
      title: '用户',
      key: 'user',
      render: (_, m) => (
        <div>
          <div>{m.username || '-'}</div>
          <div className="mono-id">{m.email || m.user_id}</div>
        </div>
      ),
    },
    {
      title: '状态',
      key: 'status',
      render: (_, m) => {
        const st = labelMemberStatus(m);
        return <Tag color={st.color}>{st.text}</Tag>;
      },
    },
    {
      title: '角色',
      dataIndex: 'role',
      key: 'role',
      render: (role, m) =>
        role === 'owner' ? (
          <Tag color="gold">{MEMBER_ROLE_LABELS.owner}</Tag>
        ) : (
          <Select
            size="small"
            value={role}
            options={EDITABLE_MEMBER_ROLES}
            style={{ width: 120 }}
            onChange={(next) => handleRoleChange(m, next)}
          />
        ),
    },
    {
      title: '操作',
      key: 'ops',
      render: (_, m) =>
        m.role === 'owner' ? (
          <Typography.Text type="secondary">所有者不可移出</Typography.Text>
        ) : (
          <Button size="small" danger onClick={() => handleRemoveMember(m)}>
            移出
          </Button>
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
        title={`工作空间列表（${state?.workspaces?.length ?? 0}）`}
        extra={
          <Button onClick={onRefresh} loading={loading}>
            刷新
          </Button>
        }
      >
        <Table
          rowKey="id"
          loading={loading}
          columns={wsColumns}
          dataSource={state?.workspaces || []}
          size="small"
          pagination={{ pageSize: 10 }}
        />
      </Card>

      {selectedWs && (
        <Card
          title={`工作空间「${selectedWs.name || selectedWs.id}」成员`}
          extra={
            <Button type="primary" onClick={() => setAddModalOpen(true)}>
              添加成员
            </Button>
          }
        >
          <Table
            rowKey="user_id"
            columns={memberColumns}
            dataSource={selectedWs.members || []}
            size="small"
            pagination={false}
          />
        </Card>
      )}

      <Modal
        title={`向「${selectedWs?.name || selectedWs?.id || ''}」添加成员`}
        open={addModalOpen}
        onOk={handleAddMember}
        onCancel={() => setAddModalOpen(false)}
        confirmLoading={submitting}
        okText="下一步确认"
        cancelText="取消"
      >
        <Form form={form} layout="vertical" initialValues={{ role: 'viewer' }}>
          <Form.Item name="user_id" label="WeKnora 用户" rules={[{ required: true, message: '请选择用户' }]}>
            <Select
              showSearch
              optionFilterProp="label"
              placeholder="选择要加入的 WeKnora 用户"
              options={candidateUsers.map((u) => ({
                value: u.id,
                label: `${u.username || u.id} (${u.email || '无邮箱'})`,
              }))}
            />
          </Form.Item>
          <Form.Item
            name="role"
            label="成员角色"
            rules={[{ required: true, message: '请选择角色' }]}
            extra="不允许通过控制面授予所有者角色。"
          >
            <Select options={EDITABLE_MEMBER_ROLES} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}
