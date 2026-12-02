import { Alert, Button, Card, Col, Descriptions, Row, Space, Statistic, Tag, Typography } from 'antd';
import { formatSyncError, formatSyncSummary, formatTime, isSyncOk } from '../lib/format.js';

export default function OverviewPage({ overview, loading, syncing, onRefresh, onRunSync }) {
  const counts = overview?.counts || {};
  const sync = overview?.sync || {};
  const latest = sync.latest;
  const syncOk = isSyncOk(latest);
  const comp = latest?.comparison || latest?.compare;
  const diffs = Array.isArray(comp?.differences) ? comp.differences.length : (comp?.differences ?? null);

  return (
    <div className="section-stack">
      <Card
        title="权限同步状态"
        extra={
          <Space>
            <Button onClick={onRefresh} loading={loading}>
              刷新
            </Button>
            <Button type="primary" onClick={onRunSync} loading={syncing} disabled={!sync.configured}>
              立即同步
            </Button>
          </Space>
        }
      >
        {!sync.configured && (
          <Alert type="warning" showIcon message="未配置 WeKnora 适配器地址或控制面密钥，无法读取同步状态。" style={{ marginBottom: 12 }} />
        )}
        {sync.error && <Alert type="error" showIcon message={sync.error} style={{ marginBottom: 12 }} />}
        {syncOk === false && latest?.error && (
          <Alert
            type="error"
            showIcon
            message="最近一次权限同步失败"
            description={formatSyncError(latest.error)}
            style={{ marginBottom: 12 }}
          />
        )}
        {overview?.state_error && (
          <Alert type="warning" showIcon message={overview.state_error} style={{ marginBottom: 12 }} />
        )}
        {overview?.links_error && (
          <Alert type="warning" showIcon message={overview.links_error} style={{ marginBottom: 12 }} />
        )}
        {overview?.platform_users_note && (
          <Alert type="info" showIcon message={overview.platform_users_note} style={{ marginBottom: 12 }} />
        )}

        <Descriptions bordered size="small" column={{ xs: 1, sm: 2, md: 3 }}>
          <Descriptions.Item label="同步开关">
            {sync.enabled === true ? (
              <Tag color="success">已启用</Tag>
            ) : sync.enabled === false ? (
              <Tag color="default">未启用</Tag>
            ) : (
              <Tag>未知</Tag>
            )}
          </Descriptions.Item>
          <Descriptions.Item label="最近同步时间">{formatTime(latest?.finished_at)}</Descriptions.Item>
          <Descriptions.Item label="最近状态">
            {syncOk === true ? (
              <Tag color="success">正常</Tag>
            ) : syncOk === false ? (
              <Tag color="error">失败</Tag>
            ) : (
              <Tag>暂无记录</Tag>
            )}
          </Descriptions.Item>
          <Descriptions.Item label="耗时">
            {typeof latest?.duration_ms === 'number' ? `${latest.duration_ms} ms` : '-'}
          </Descriptions.Item>
          <Descriptions.Item label="自检比对">
            {comp ? (
              diffs === 0 ? (
                <Tag color="success">一致（{comp.matched}/{comp.total}）</Tag>
              ) : (
                <Tag color="warning">存在 {diffs} 项差异（{comp.matched}/{comp.total}）</Tag>
              )
            ) : (
              '-'
            )}
          </Descriptions.Item>
          <Descriptions.Item label="最近自检时间">
            {formatTime(latest?.last_comparison_at || overview?.state_at)}
          </Descriptions.Item>
          <Descriptions.Item label="变更摘要" span={3}>
            <Typography.Text>{latest ? formatSyncSummary(latest) : '尚未执行过同步'}</Typography.Text>
          </Descriptions.Item>
        </Descriptions>
      </Card>

      <Row gutter={[16, 16]}>
        <Col xs={12} sm={8} md={6}>
          <Card>
            <Statistic title="工作空间" value={counts.workspaces ?? 0} />
          </Card>
        </Col>
        <Col xs={12} sm={8} md={6}>
          <Card>
            <Statistic title="知识库" value={counts.kbs ?? 0} />
          </Card>
        </Col>
        <Col xs={12} sm={8} md={6}>
          <Card>
            <Statistic title="WeKnora 用户" value={counts.weknora_users ?? 0} />
          </Card>
        </Col>
        <Col xs={12} sm={8} md={6}>
          <Card>
            <Statistic title="账号关联" value={counts.links ?? 0} />
          </Card>
        </Col>
        <Col xs={12} sm={8} md={6}>
          <Card>
            <Statistic title="共享空间" value={counts.shared_spaces ?? 0} />
          </Card>
        </Col>
        <Col xs={12} sm={8} md={6}>
          <Card>
            <Statistic title="知识库共享" value={counts.kb_shares ?? 0} />
          </Card>
        </Col>
        <Col xs={12} sm={8} md={6}>
          <Card>
            <Statistic title="智能体共享" value={counts.agent_shares ?? 0} />
          </Card>
        </Col>
        <Col xs={12} sm={8} md={6}>
          <Card>
            <Statistic
              title="平台用户"
              value={overview?.config?.auth_server_admin ? (counts.platform_users ?? 0) : '未配置'}
            />
          </Card>
        </Col>
      </Row>
    </div>
  );
}
