import { Alert, Button, Card, Checkbox, DatePicker, Form, Input, Select, Space, Table, Tag, Tooltip, Typography } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { apiFetch } from '../lib/api.js';
import {
  OPERATION_LABELS,
  buildStateNameMaps,
  formatAuditSummary,
  formatTime,
  labelOperation,
} from '../lib/format.js';

const { RangePicker } = DatePicker;

export default function AuditLogPage({ state, refreshKey }) {
  const [items, setItems] = useState([]);
  const [nextCursor, setNextCursor] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [showSystemSync, setShowSystemSync] = useState(false);
  const [form] = Form.useForm();
  const stateNames = useMemo(() => buildStateNameMaps(state), [state]);

  const fetchLogs = async ({ cursor = null, append = false, includeSystem = showSystemSync } = {}) => {
    setLoading(true);
    setError(null);
    const filters = form.getFieldsValue();
    const range = filters.timeRange;
    const start = range?.[0] ? range[0].toISOString() : undefined;
    const end = range?.[1] ? range[1].toISOString() : undefined;
    try {
      const res = await apiFetch('/api/audit-log', {
        params: {
          actor: filters.actor,
          operation: filters.operation,
          object: filters.object,
          start,
          end,
          actor_only: includeSystem ? 'false' : 'true',
          cursor,
          limit: 50,
        },
      });
      if (res.error) setError(res.error);
      setItems((prev) => (append ? [...prev, ...(res.items || [])] : res.items || []));
      setNextCursor(res.next_cursor || null);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchLogs({ includeSystem: showSystemSync });
  }, [refreshKey, showSystemSync]);

  const columns = [
    {
      title: '时间',
      dataIndex: 'created_at',
      key: 'time',
      width: 170,
      render: (val, r) => formatTime(val || r.created_at_local),
    },
    {
      title: '操作人',
      dataIndex: 'actor',
      key: 'actor',
      width: 130,
      render: (v, r) => v || <Typography.Text type="secondary">系统（{r.caller || 'sync'}）</Typography.Text>,
    },
    {
      title: '操作类型',
      dataIndex: 'operation',
      key: 'operation',
      width: 180,
      render: (op) => (
        <Tooltip title={op}>
          <Tag color="blue">{labelOperation(op)}</Tag>
        </Tooltip>
      ),
    },
    { title: '对象', dataIndex: 'object', key: 'object', className: 'mono-id' },
    {
      title: '变更摘要',
      key: 'summary',
      render: (_, record) => <Typography.Text>{formatAuditSummary(record, stateNames)}</Typography.Text>,
    },
  ];

  return (
    <Card
      title="操作审计"
      extra={
        <Checkbox checked={showSystemSync} onChange={(e) => setShowSystemSync(e.target.checked)}>
          显示系统同步记录
        </Checkbox>
      }
    >
      <Form
        form={form}
        layout="inline"
        onFinish={() => fetchLogs()}
        style={{ marginBottom: 16, rowGap: 8 }}
      >
        <Form.Item name="actor">
          <Input placeholder="操作人，如 admin" allowClear style={{ width: 130 }} />
        </Form.Item>
        <Form.Item name="operation">
          <Select
            placeholder="操作类型"
            allowClear
            style={{ width: 180 }}
            options={Object.entries(OPERATION_LABELS).map(([value, label]) => ({ value, label }))}
          />
        </Form.Item>
        <Form.Item name="object">
          <Input placeholder="对象关键词" allowClear style={{ width: 150 }} />
        </Form.Item>
        <Form.Item name="timeRange">
          <RangePicker showTime placeholder={['开始时间', '结束时间']} />
        </Form.Item>
        <Form.Item>
          <Space>
            <Button type="primary" htmlType="submit" loading={loading}>
              查询
            </Button>
            <Button
              onClick={() => {
                form.resetFields();
                fetchLogs();
              }}
            >
              重置
            </Button>
          </Space>
        </Form.Item>
      </Form>

      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}

      <Table
        rowKey="id"
        loading={loading}
        columns={columns}
        dataSource={items}
        size="small"
        pagination={false}
        expandable={{
          rowExpandable: (record) => Boolean(record.detail),
          expandedRowRender: (record) => (
            <pre style={{ margin: 0, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>
              {JSON.stringify(record.detail, null, 2)}
            </pre>
          ),
        }}
      />

      {nextCursor && (
        <div style={{ marginTop: 12, textAlign: 'center' }}>
          <Button onClick={() => fetchLogs({ cursor: nextCursor, append: true })} loading={loading}>
            加载更多
          </Button>
        </div>
      )}
    </Card>
  );
}
