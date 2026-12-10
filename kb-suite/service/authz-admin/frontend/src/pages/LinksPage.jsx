import { Alert, Button, Card, Form, Input, Modal, Select, Space, Table, Tag } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { apiFetch } from '../lib/api.js';
import { buildStateNameMaps, formatTime } from '../lib/format.js';

export default function LinksPage({ state, refreshKey }) {
  const [links, setLinks] = useState([]);
  const [configured, setConfigured] = useState(true);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [feedback, setFeedback] = useState(null);
  const [platformUsers, setPlatformUsers] = useState([]);
  const [modalOpen, setModalOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [syncingUsers, setSyncingUsers] = useState(false);
  const [form] = Form.useForm();
  const userNameMap = useMemo(() => buildStateNameMaps(state).users, [state]);

  const loadData = async () => {
    setLoading(true);
    setError(null);
    try {
      const [linksRes, usersRes] = await Promise.all([apiFetch('/api/links'), apiFetch('/api/users')]);
      setConfigured(linksRes.configured);
      setLinks(linksRes.items || []);
      setError(linksRes.error || null);
      setPlatformUsers(usersRes.platform_users || []);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  const handleSyncAndRefreshUsers = async () => {
    setSyncingUsers(true);
    try {
      await apiFetch('/api/sync/platform-users', { method: 'POST' });
    } catch {
      // 即使同步接口未配置也继续刷新列表
    }
    try {
      const usersRes = await apiFetch('/api/users');
      setPlatformUsers(usersRes.platform_users || []);
    } catch (err) {
      setFeedback({ type: 'error', message: '刷新平台用户列表失败', description: err.message });
    } finally {
      setSyncingUsers(false);
    }
  };

  useEffect(() => {
    loadData();
  }, [refreshKey]);

  const handleAdd = async () => {
    try {
      const values = await form.validateFields();
      const platformUser = values.platform_user.trim();
      const externalUser = values.external_user.trim();
      const extName = userNameMap[externalUser] || externalUser;
      Modal.confirm({
        title: '确认创建账号关联',
        content: `将平台用户「${platformUser}」手动关联到 WeKnora 用户「${extName}」？`,
        okText: '确认关联',
        cancelText: '取消',
        onOk: async () => {
          setSubmitting(true);
          try {
            const res = await apiFetch('/api/links', {
              method: 'POST',
              body: { platform_user: platformUser, external_user: externalUser },
            });
            const changeText = `已关联平台用户 ${platformUser} 与 ${extName}`;
            if (res.audit_warning) {
              setFeedback({
                type: 'warning',
                message: changeText,
                description: `权限服务已生效；${res.audit_warning}`,
              });
            } else {
              setFeedback({
                type: 'success',
                message: changeText,
                description: '权限服务已生效',
              });
            }
            setModalOpen(false);
            form.resetFields();
            await loadData();
          } catch (err) {
            setFeedback({ type: 'error', message: '创建账号关联失败', description: err.message });
          } finally {
            setSubmitting(false);
          }
        },
      });
    } catch {
      // validation
    }
  };

  const handleDelete = (link) => {
    const extName = userNameMap[link.external_user] || link.external_user;
    Modal.confirm({
      title: '确认解除账号关联',
      content: `将解除平台用户「${link.platform_user}」与 WeKnora 用户「${extName}」的关联？解除后该平台用户将不再继承对应 WeKnora 账号的权限。`,
      okText: '确认解除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          const res = await apiFetch(`/api/links/${encodeURIComponent(link.id)}`, { method: 'DELETE' });
          const changeText = `已解除平台用户 ${link.platform_user} 与 ${extName} 的关联`;
          if (res.audit_warning) {
            setFeedback({
              type: 'warning',
              message: changeText,
              description: `权限服务已生效；${res.audit_warning}`,
            });
          } else {
            setFeedback({
              type: 'success',
              message: changeText,
              description: '权限服务已生效',
            });
          }
          await loadData();
        } catch (err) {
          setFeedback({ type: 'error', message: '解除账号关联失败', description: err.message });
        }
      },
    });
  };

  const columns = [
    { title: '平台用户', dataIndex: 'platform_user', key: 'platform_user' },
    { title: 'WeKnora 外部用户', dataIndex: 'external_user', key: 'external_user', className: 'mono-id' },
    {
      title: '关联方式',
      dataIndex: 'method',
      key: 'method',
      render: (m) => (m === 'manual' ? <Tag color="blue">手动关联</Tag> : <Tag color="success">邮箱自动关联</Tag>),
    },
    { title: '创建时间', dataIndex: 'created_at', key: 'created_at', render: formatTime },
    {
      title: '操作',
      key: 'ops',
      render: (_, record) => (
        <Button size="small" danger onClick={() => handleDelete(record)}>
          解除关联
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
        title={`邮箱与账号关联（${links.length}）`}
        extra={
          <Space>
            <Button onClick={loadData} loading={loading}>
              刷新
            </Button>
            <Button type="primary" onClick={() => setModalOpen(true)} disabled={!configured}>
              手动关联
            </Button>
          </Space>
        }
      >
        {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}
        <Table rowKey="id" loading={loading} columns={columns} dataSource={links} size="small" pagination={{ pageSize: 15 }} />

        <Modal
          title="手动关联平台用户与 WeKnora 用户"
          open={modalOpen}
          onOk={handleAdd}
          onCancel={() => setModalOpen(false)}
          confirmLoading={submitting}
          okText="下一步确认"
          cancelText="取消"
        >
          <Form form={form} layout="vertical">
            <Form.Item
              name="platform_user"
              label={
                <Space size={8}>
                  <span>平台用户名</span>
                  <Button
                    type="link"
                    size="small"
                    style={{ padding: 0, height: 'auto' }}
                    loading={syncingUsers}
                    onClick={handleSyncAndRefreshUsers}
                  >
                    同步并刷新列表
                  </Button>
                </Space>
              }
              rules={[{ required: true, message: '请输入或选择平台用户名' }]}
            >
              {platformUsers.length > 0 ? (
                <Select
                  showSearch
                  placeholder="选择平台用户"
                  options={platformUsers.map((u) => ({
                    value: u.username,
                    label: `${u.username}${u.email ? ` (${u.email})` : ''}`,
                  }))}
                />
              ) : (
                <Input placeholder="输入 auth-server 中的用户名，例如 alice" />
              )}
            </Form.Item>
            <Form.Item name="external_user" label="WeKnora 用户" rules={[{ required: true, message: '请选择 WeKnora 用户' }]}>
              <Select
                showSearch
                optionFilterProp="label"
                placeholder="选择 WeKnora 用户"
                options={(state?.users || []).map((u) => ({
                  value: u.authz_id || `ext:wk/${u.id}`,
                  label: `${u.username || u.id} (${u.email || '无邮箱'}) · ${u.authz_id || u.id}`,
                }))}
              />
            </Form.Item>
          </Form>
        </Modal>
      </Card>
    </div>
  );
}
