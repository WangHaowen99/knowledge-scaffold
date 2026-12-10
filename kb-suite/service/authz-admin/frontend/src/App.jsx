import { Alert, Button, Card, Form, Input, Layout, Menu, Modal, Space, Spin, Tag, Typography, message } from 'antd';
import { useCallback, useEffect, useState } from 'react';
import { apiFetch } from './lib/api.js';
import { formatShortTime, formatSyncError, formatSyncSummary, isSyncOk } from './lib/format.js';
import AccessLogPage from './pages/AccessLogPage.jsx';
import AuditLogPage from './pages/AuditLogPage.jsx';
import KbsPage from './pages/KbsPage.jsx';
import LinksPage from './pages/LinksPage.jsx';
import OverviewPage from './pages/OverviewPage.jsx';
import SharedSpacesPage from './pages/SharedSpacesPage.jsx';
import UsersPage from './pages/UsersPage.jsx';
import WorkspacesPage from './pages/WorkspacesPage.jsx';

const { Header, Sider, Content } = Layout;

const NAV_ITEMS = [
  { key: 'overview', label: '概览' },
  { key: 'users', label: '用户' },
  { key: 'kbs', label: '知识库' },
  { key: 'workspaces', label: '工作空间' },
  { key: 'shared-spaces', label: '共享空间' },
  { key: 'links', label: '邮箱关联' },
  { key: 'access-log', label: '访问记录' },
  { key: 'audit-log', label: '操作审计' },
];

export default function App() {
  const [sessionLoading, setSessionLoading] = useState(true);
  const [session, setSession] = useState(null);
  const [ssoError, setSsoError] = useState(null);
  const [loginError, setLoginError] = useState(null);
  const [loginSubmitting, setLoginSubmitting] = useState(false);

  const [activeKey, setActiveKey] = useState('overview');
  const [selectedWorkspaceId, setSelectedWorkspaceId] = useState(null);
  const [overview, setOverview] = useState(null);
  const [stateData, setStateData] = useState(null);
  const [dataLoading, setDataLoading] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [syncFeedback, setSyncFeedback] = useState(null);
  const [refreshKey, setRefreshKey] = useState(0);

  const loadSession = useCallback(async () => {
    setSessionLoading(true);
    try {
      const res = await apiFetch('/api/session');
      setSession(res.current);
      setSsoError(res.sso_error || null);
    } catch {
      setSession({ authenticated: false });
      setSsoError(null);
    } finally {
      setSessionLoading(false);
    }
  }, []);

  const loadCoreData = useCallback(async () => {
    setDataLoading(true);
    try {
      const [ov, st] = await Promise.all([apiFetch('/api/overview'), apiFetch('/api/state')]);
      setOverview(ov);
      setStateData(st.state || null);
      setRefreshKey((k) => k + 1);
    } catch (err) {
      if (err.status === 401 || err.status === 403) {
        setSession({ authenticated: false });
        setLoginError(err.message);
      } else {
        message.error(err.message);
      }
    } finally {
      setDataLoading(false);
    }
  }, []);

  useEffect(() => {
    loadSession();
  }, [loadSession]);

  useEffect(() => {
    if (session?.authenticated) {
      loadCoreData();
    }
  }, [session?.authenticated, loadCoreData]);

  useEffect(() => {
    if (!session?.authenticated) return undefined;
    const timer = setInterval(async () => {
      try {
        const ov = await apiFetch('/api/overview');
        setOverview(ov);
      } catch (err) {
        if (err.status === 401 || err.status === 403) {
          setSession({ authenticated: false });
        }
      }
    }, 30000);
    return () => clearInterval(timer);
  }, [session?.authenticated]);

  const handleLogin = async (values) => {
    setLoginSubmitting(true);
    setLoginError(null);
    try {
      const res = await apiFetch('/api/auth/login', {
        method: 'POST',
        body: { username: values.username.trim(), password: values.password },
      });
      setSession(res.current);
    } catch (err) {
      setLoginError(err.message);
    } finally {
      setLoginSubmitting(false);
    }
  };

  const handleLogout = async () => {
    if (session?.auth_mode === 'sso') {
      try {
        await fetch('/auth/logout', { method: 'POST', credentials: 'same-origin' });
      } catch {
        // ignore
      }
      window.location.href = '/auth/login';
      return;
    }
    try {
      await apiFetch('/api/auth/logout', { method: 'POST' });
    } catch {
      // ignore
    }
    setSession({ authenticated: false });
    setOverview(null);
    setStateData(null);
    setSyncFeedback(null);
  };

  const handleRunSync = () => {
    Modal.confirm({
      title: '确认立即同步权限',
      content: '将立即从 WeKnora 读取最新权限快照并全量写入权限服务，同时执行自检比对。确认继续？',
      okText: '立即同步',
      cancelText: '取消',
      onOk: async () => {
        setSyncing(true);
        try {
          const res = await apiFetch('/api/sync', { method: 'POST' });
          const summaryPayload = res.sync_summary || res.sync;
          const summary = formatSyncSummary(summaryPayload);
          const syncFailed = isSyncOk(summaryPayload) === false;
          if (syncFailed) {
            setSyncFeedback({
              type: 'error',
              message: '立即同步失败',
              description: formatSyncError(summaryPayload?.error) || summary,
            });
          } else if (res.audit_warning) {
            setSyncFeedback({
              type: 'warning',
              message: `同步已完成（${summary}）`,
              description: res.audit_warning,
            });
          } else {
            setSyncFeedback({
              type: 'success',
              message: '立即同步已完成',
              description: summary,
            });
          }
          await loadCoreData();
        } catch (err) {
          setSyncFeedback({
            type: 'error',
            message: '立即同步失败',
            description: err.message,
          });
        } finally {
          setSyncing(false);
        }
      },
    });
  };

  if (sessionLoading) {
    return (
      <div className="admin-login-wrap">
        <Spin size="large" />
      </div>
    );
  }

  if (!session?.authenticated) {
    if (ssoError) {
      return (
        <div className="admin-login-wrap">
          <Card className="admin-login-card" title="权限控制面 · 无访问权限">
            <Alert type="error" showIcon message={ssoError} style={{ marginBottom: 16 }} />
            <Typography.Paragraph type="secondary">
              当前登录账号不是平台管理员，无法访问权限控制面。
            </Typography.Paragraph>
            <Space style={{ width: '100%', justifyContent: 'space-between' }}>
              <Button type="primary" href="/">
                返回工作台
              </Button>
              <Button
                onClick={async () => {
                  try {
                    await fetch('/auth/logout', { method: 'POST', credentials: 'same-origin' });
                  } catch {
                    // ignore
                  }
                  window.location.href = '/auth/login';
                }}
              >
                切换账号
              </Button>
            </Space>
          </Card>
        </div>
      );
    }
    return (
      <div className="admin-login-wrap">
        <Card className="admin-login-card" title="权限控制面 · 平台管理员登录">
          <Typography.Paragraph type="secondary">
            仅限平台管理员（auth-server role=admin）登录使用。
          </Typography.Paragraph>
          {loginError && <Alert type="error" showIcon message={loginError} style={{ marginBottom: 16 }} />}
          <Form layout="vertical" onFinish={handleLogin} autoComplete="off">
            <Form.Item name="username" label="管理员用户名" rules={[{ required: true, message: '请输入用户名' }]}>
              <Input placeholder="例如 admin" autoFocus />
            </Form.Item>
            <Form.Item name="password" label="密码" rules={[{ required: true, message: '请输入密码' }]}>
              <Input.Password placeholder="输入密码" />
            </Form.Item>
            <Form.Item style={{ marginBottom: 0 }}>
              <Button type="primary" htmlType="submit" block loading={loginSubmitting}>
                登录
              </Button>
            </Form.Item>
          </Form>
        </Card>
      </div>
    );
  }

  const latestSync = overview?.sync?.latest;
  const syncOk = isSyncOk(latestSync);
  const shortTime = formatShortTime(latestSync?.finished_at);
  const syncBadge =
    syncOk === true ? (
      <Tag color="success">{shortTime ? `同步正常 · ${shortTime}` : '同步正常'}</Tag>
    ) : syncOk === false ? (
      <Tag color="error">同步失败</Tag>
    ) : (
      <Tag>同步未知</Tag>
    );

  const renderPage = () => {
    switch (activeKey) {
      case 'overview':
        return (
          <OverviewPage
            overview={overview}
            loading={dataLoading}
            syncing={syncing}
            onRefresh={loadCoreData}
            onRunSync={handleRunSync}
          />
        );
      case 'users':
        return <UsersPage state={stateData} refreshKey={refreshKey} currentUsername={session.username} />;
      case 'kbs':
        return (
          <KbsPage
            state={stateData}
            loading={dataLoading}
            onRefresh={loadCoreData}
            onManageWorkspace={(wsId) => {
              setSelectedWorkspaceId(wsId != null ? String(wsId) : null);
              setActiveKey('workspaces');
            }}
          />
        );
      case 'workspaces':
        return (
          <WorkspacesPage
            state={stateData}
            loading={dataLoading}
            onRefresh={loadCoreData}
            selectedWsId={selectedWorkspaceId}
            onSelectWs={setSelectedWorkspaceId}
          />
        );
      case 'shared-spaces':
        return <SharedSpacesPage state={stateData} loading={dataLoading} onRefresh={loadCoreData} />;
      case 'links':
        return <LinksPage state={stateData} refreshKey={refreshKey} />;
      case 'access-log':
        return <AccessLogPage state={stateData} refreshKey={refreshKey} />;
      case 'audit-log':
        return <AuditLogPage state={stateData} refreshKey={refreshKey} />;
      default:
        return null;
    }
  };

  return (
    <Layout className="admin-layout">
      <Sider width={210} className="admin-sider" breakpoint="lg" collapsedWidth={64}>
        <div className="admin-sider-brand">权限控制面</div>
        <Menu
          mode="inline"
          selectedKeys={[activeKey]}
          items={NAV_ITEMS}
          onClick={({ key }) => setActiveKey(key)}
          style={{ borderRight: 0 }}
        />
      </Sider>
      <Layout>
        <Header className="admin-header">
          <Space>
            <Typography.Text strong>
              {NAV_ITEMS.find((i) => i.key === activeKey)?.label || '权限控制面'}
            </Typography.Text>
            {syncBadge}
          </Space>
          <Space>
            {session.auth_mode === 'sso' && (
              <Button size="small" href="/">
                返回工作台
              </Button>
            )}
            <Button
              size="small"
              type="primary"
              onClick={handleRunSync}
              loading={syncing}
              disabled={!overview?.sync?.configured}
            >
              立即同步
            </Button>
            <Tag color="blue">管理员：{session.username}</Tag>
            <Button size="small" onClick={handleLogout}>
              退出
            </Button>
          </Space>
        </Header>
        <Content className="admin-content">
          {syncFeedback && (
            <Alert
              type={syncFeedback.type}
              showIcon
              closable
              message={syncFeedback.message}
              description={syncFeedback.description}
              onClose={() => setSyncFeedback(null)}
              style={{ marginBottom: 16 }}
            />
          )}
          {renderPage()}
        </Content>
      </Layout>
    </Layout>
  );
}
