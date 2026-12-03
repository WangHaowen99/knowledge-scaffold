import { Alert, Button, Card, DatePicker, Form, Input, Select, Space, Table, Tag, Tooltip } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { apiFetch } from '../lib/api.js';
import {
  PERMISSION_LABELS,
  PERMISSION_ORDER,
  formatTime,
  labelMode,
  labelPermission,
} from '../lib/format.js';

const { RangePicker } = DatePicker;

const ACTION_OPTIONS = PERMISSION_ORDER.map((key) => ({
  value: key,
  label: `${PERMISSION_LABELS[key]} (${key})`,
}));

export default function AccessLogPage({ state, refreshKey }) {
  const [items, setItems] = useState([]);
  const [nextCursor, setNextCursor] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [form] = Form.useForm();

  const kbsById = useMemo(() => {
    const m = {};
    for (const kb of state?.kbs || []) {
      if (kb.id) m[kb.id] = kb.name || kb.id;
      if (kb.authz_id) m[kb.authz_id] = kb.name || kb.id;
    }
    return m;
  }, [state]);

  const usersById = useMemo(() => {
    const m = {};
    for (const u of state?.users || []) {
      const label = u.username || u.email || u.id;
      if (u.id) m[u.id] = label;
      if (u.authz_id) m[u.authz_id] = label;
    }
    return m;
  }, [state]);

  const fetchLogs = async ({ cursor = null, append = false } = {}) => {
    setLoading(true);
    setError(null);
    const filters = form.getFieldsValue();
    const range = filters.timeRange;
    const start = range?.[0] ? range[0].toISOString() : undefined;
    const end = range?.[1] ? range[1].toISOString() : undefined;
    try {
      const res = await apiFetch('/api/access-log', {
        params: {
          subject: filters.subject,
          resource: filters.resource,
          action: filters.action,
          decision: filters.decision,
          trace: filters.trace,
          start,
          end,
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
    fetchLogs();
  }, [refreshKey]);

  const columns = [
    {
      title: '时间',
      dataIndex: 'created_at',
      key: 'time',
      width: 170,
      render: (val, r) => formatTime(val || r.created_at_local),
    },
    {
      title: '用户',
      key: 'subject',
      render: (_, r) => {
        const display = usersById[r.subject_id] || r.subject_id;
        return (
          <div>
            <div>{display || '-'}</div>
            {display !== r.subject_id && <div className="mono-id">{r.subject_id}</div>}
          </div>
        );
      },
    },
    {
      title: '知识库 / 资源',
      key: 'resource',
      render: (_, r) => {
        if (!r.resource_id) {
          return r.resource_type === 'kb' ? '全部知识库（列表/检索）' : r.resource_type || '-';
        }
        const kbName = kbsById[r.resource_id];
        return kbName ? (
          <div>
            <div>{kbName}</div>
            <div className="mono-id">{r.resource_id}</div>
          </div>
        ) : (
          <span className="mono-id">{`${r.resource_type}:${r.resource_id}`}</span>
        );
      },
    },
    {
      title: '动作',
      dataIndex: 'action',
      key: 'action',
      render: (act) => (
        <Tooltip title={act}>
          <Tag>{labelPermission(act)}</Tag>
        </Tooltip>
      ),
    },
    {
      title: '结果',
      key: 'decision',
      render: (_, r) => {
        if (r.decision === true) return <Tag color="success">允许</Tag>;
        if (r.decision === false) return <Tag color="error">拒绝</Tag>;
        if (typeof r.result_count === 'number') {
          const suffix = r.resource_type === 'kb' || r.endpoint === 'search' ? '个库' : '项';
          return <Tag color="blue">{`结果 ${r.result_count} ${suffix}`}</Tag>;
        }
        return '-';
      },
    },
    {
      title: '模式',
      dataIndex: 'mode',
      key: 'mode',
      render: (v) =>
        v ? (
          <Tooltip title={v}>
            <Tag color={v === 'enforce' ? 'green' : v === 'shadow' ? 'orange' : 'default'}>{labelMode(v)}</Tag>
          </Tooltip>
        ) : (
          '-'
        ),
    },
    { title: '调用方', dataIndex: 'caller', key: 'caller' },
    {
      title: '经 Swarm',
      key: 'swarm',
      render: (_, r) =>
        r.participant || r.trace ? (
          <div>
            {r.participant && <div>{r.participant}</div>}
            {r.trace && (
              <Tooltip title="点击按这个追踪编号筛选">
                <a
                  className="mono-id"
                  onClick={() => {
                    form.setFieldsValue({ trace: r.trace });
                    fetchLogs();
                  }}
                >
                  {r.trace.slice(0, 12)}
                </a>
              </Tooltip>
            )}
          </div>
        ) : (
          '-'
        ),
    },
  ];

  return (
    <Card title="访问记录（已排除同步自检请求）">
      <Form
        form={form}
        layout="inline"
        onFinish={() => fetchLogs()}
        style={{ marginBottom: 16, rowGap: 8 }}
      >
        <Form.Item name="subject">
          <Input placeholder="用户，如 alice" allowClear style={{ width: 140 }} />
        </Form.Item>
        <Form.Item name="resource">
          <Input placeholder="知识库 ID，如 wk_xxx" allowClear style={{ width: 160 }} />
        </Form.Item>
        <Form.Item name="trace">
          <Input placeholder="Swarm 追踪编号" allowClear style={{ width: 160 }} />
        </Form.Item>
        <Form.Item name="action">
          <Select
            placeholder="动作"
            allowClear
            style={{ width: 150 }}
            options={ACTION_OPTIONS}
          />
        </Form.Item>
        <Form.Item name="decision">
          <Select
            placeholder="结果"
            allowClear
            style={{ width: 100 }}
            options={[
              { value: 'true', label: '允许' },
              { value: 'false', label: '拒绝' },
            ]}
          />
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

      <Table rowKey="id" loading={loading} columns={columns} dataSource={items} size="small" pagination={false} />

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
