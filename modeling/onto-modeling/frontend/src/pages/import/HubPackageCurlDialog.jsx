import { useCallback, useEffect, useState } from 'react';
import { Alert, Button, Empty, Input, Modal, Segmented, Select, Space, Table, Tag, Tooltip, Typography } from 'antd';
import { CircleHelp, Copy, Eye, EyeOff, FileText } from 'lucide-react';
import { useApp } from '../../app/context.js';
import { toast } from '../../app/toast.jsx';
import { buildHubCurlCommand, hubPackageCurlPaths, maskHubCurlCommand } from '../../lib/hubPackageMetadataView.js';
import { HUB_QUERY_API_DOCS, formatHubQueryApiDocMarkdown } from '../../lib/hubQueryApiDocs.js';

function notifyCopy(ok, successText) {
  if (ok) toast(successText, 'check');
  else toast('复制失败，请手动选择内容复制', 'alert');
}

function copyWithTextarea(text) {
  const textarea = document.createElement('textarea');
  textarea.value = text;
  textarea.setAttribute('readonly', '');
  textarea.style.position = 'fixed';
  textarea.style.left = '-9999px';
  textarea.style.top = '0';
  textarea.style.opacity = '0';
  document.body.appendChild(textarea);
  textarea.focus();
  textarea.select();
  let copied = false;
  try {
    copied = document.execCommand('copy');
  } catch {
    copied = false;
  }
  textarea.remove();
  return copied;
}

function copyText(text, successText = '复制成功') {
  if (navigator.clipboard?.writeText) {
    navigator.clipboard.writeText(text).then(
      () => notifyCopy(true, successText),
      () => notifyCopy(copyWithTextarea(text), successText),
    );
    return;
  }
  notifyCopy(copyWithTextarea(text), successText);
}

const QUERY_PARAM_COLUMNS = [
  { title: '参数名', dataIndex: 'name', width: 120, render: (v) => <code>{v}</code> },
  { title: '类型', dataIndex: 'type', width: 100, render: (v) => <code>{v}</code> },
  { title: '默认值', dataIndex: 'defaultValue', width: 84, render: (v) => <code>{v}</code> },
  { title: '含义', dataIndex: 'meaning', width: 130 },
  { title: '用途说明', dataIndex: 'usage' },
];

const RESPONSE_FIELD_COLUMNS = [
  { title: '字段名', dataIndex: 'field', width: 220, render: (v) => <code>{v}</code> },
  { title: '类型', dataIndex: 'type', width: 130, render: (v) => <code>{v}</code> },
  { title: '含义', dataIndex: 'meaning', width: 150 },
  { title: '用途说明', dataIndex: 'usage' },
];

function ApiDocModal({ doc, onClose }) {
  const [viewMode, setViewMode] = useState('table');
  const [copiedFlag, setCopiedFlag] = useState(false);
  useEffect(() => {
    if (doc) {
      setViewMode('table');
      setCopiedFlag(false);
    }
  }, [doc]);
  const markdown = doc ? formatHubQueryApiDocMarkdown(doc) : '';
  const handleCopyMarkdown = () => {
    copyText(markdown, '已复制 Markdown 接口文档');
    setCopiedFlag(true);
    setTimeout(() => setCopiedFlag(false), 1800);
  };
  return <Modal
    title={doc ? `接口文档 · ${doc.title}` : '接口文档'}
    rootClassName="hub-api-doc-modal"
    centered
    zIndex={1200}
    destroyOnHidden
    open={Boolean(doc)}
    onCancel={onClose}
    width={920}
    footer={<Space>
      <Button icon={<Copy size={14} />} onClick={handleCopyMarkdown}>
        {copiedFlag ? '已复制' : '复制 Markdown'}
      </Button>
      <Button type="primary" onClick={onClose}>关闭</Button>
    </Space>}
  >
    {doc && <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <div className="hub-api-doc-toolbar">
        <Space wrap size="small">
          <Tag color="blue">{doc.method}</Tag>
          <Typography.Text code>{doc.path}</Typography.Text>
          <Typography.Text type="secondary">请求头：Authorization: Bearer &lt;查询凭证&gt;</Typography.Text>
        </Space>
        <Segmented
          size="small"
          value={viewMode}
          onChange={setViewMode}
          options={[
            { label: '表格视图', value: 'table' },
            { label: 'Markdown 源码', value: 'markdown' },
          ]}
        />
      </div>
      <Typography.Text type="secondary">{doc.summary}</Typography.Text>
      {viewMode === 'table' ? <>
        {doc.queryParams?.length > 0 && <>
          <Typography.Text strong>查询参数（Query）</Typography.Text>
          <Table size="small" rowKey="name" pagination={false} dataSource={doc.queryParams} columns={QUERY_PARAM_COLUMNS} />
        </>}
        <Typography.Text strong>响应字段说明（JSON）</Typography.Text>
        <Table size="small" rowKey="field" pagination={false} scroll={{ y: 420 }} dataSource={doc.fields} columns={RESPONSE_FIELD_COLUMNS} />
      </> : <Input.TextArea
        className="hub-api-doc-markdown"
        readOnly
        value={markdown}
        autoSize={{ minRows: 14, maxRows: 24 }}
        onFocus={(event) => event.target.select()}
      />}
    </Space>}
  </Modal>;
}

function CurlCommandSection({ title, description, command, hasCredential, onOpenDoc }) {
  const [showCredential, setShowCredential] = useState(false);
  const [copiedFlag, setCopiedFlag] = useState(false);
  useEffect(() => {
    setShowCredential(false);
    setCopiedFlag(false);
  }, [command]);
  const handleCopy = () => {
    copyText(command, hasCredential ? 'Curl 复制成功' : 'Curl 模板复制成功');
    setCopiedFlag(true);
    setTimeout(() => setCopiedFlag(false), 1800);
  };
  return <section className="hub-curl-command-section">
    <div className="hub-curl-command-heading">
      <div><b>{title}</b><Typography.Text type="secondary">{description}</Typography.Text></div>
      <Tag color="blue">GET · 无请求体</Tag>
    </div>
    <Input.TextArea className="hub-curl-command" readOnly
      value={hasCredential && !showCredential ? maskHubCurlCommand(command) : command}
      autoSize={{ minRows: 5, maxRows: 10 }} onFocus={(event) => event.target.select()} />
    <Space wrap>
      <Button type="primary" icon={<Copy size={14} />} onClick={handleCopy}>
        {copiedFlag ? '已复制' : (hasCredential ? '复制此 Curl' : '复制 Curl 模板')}
      </Button>
      <Button icon={showCredential ? <EyeOff size={14} /> : <Eye size={14} />} disabled={!hasCredential}
        onClick={() => setShowCredential((value) => !value)}>
        {showCredential ? '隐藏鉴权' : '显示鉴权'}
      </Button>
      <Button icon={<FileText size={14} />} onClick={onOpenDoc}>
        接口文档
      </Button>
    </Space>
  </section>;
}

const ttlOptions = [
  { value: 1, label: '1 天' },
  { value: 7, label: '7 天' },
  { value: 30, label: '30 天' },
  { value: 'unlimited', label: '无限制' },
];
// Browser timers can wait at most a signed 32-bit number of milliseconds.
const MAX_TIMER_DELAY_MS = 2_147_483_647;

const MAX_QUERY_CREDENTIALS = 3;
const EXISTING_CREDENTIAL_PLACEHOLDER = '请填入已保存的查询凭证（明文仅签发时展示一次，遗忘可销毁后重新生成）';

function HubCurlContent({ packageItem, release }) {
  const { api } = useApp();
  const [targetOrigin, setTargetOrigin] = useState(() => window.location.origin);
  const [ttlDays, setTtlDays] = useState(1);
  const [items, setItems] = useState([]);
  const [issued, setIssued] = useState(null);
  const [copiedToken, setCopiedToken] = useState(false);
  const [pending, setPending] = useState('list');
  const [error, setError] = useState('');
  const [activeDoc, setActiveDoc] = useState(null);

  const refreshCredentials = useCallback(async (signal) => {
    setPending('list');
    setError('');
    try {
      const result = await api.hubQueryCredentials(signal);
      if (signal?.aborted) return;
      setItems(result.items);
      setIssued((current) => (result.items.some((item) => item.id === current?.id) ? current : null));
    } catch {
      if (!signal?.aborted) setError('读取查询凭证失败，请刷新列表重试');
    } finally {
      if (!signal?.aborted) setPending('');
    }
  }, [api]);

  useEffect(() => {
    const controller = new AbortController();
    void refreshCredentials(controller.signal);
    return () => controller.abort();
  }, [refreshCredentials]);

  useEffect(() => {
    const nextExpiry = Math.min(...items.map((item) => item.expires_at ?? Infinity));
    if (!Number.isFinite(nextExpiry)) return undefined;
    const delay = Math.min(MAX_TIMER_DELAY_MS, Math.max(0, nextExpiry * 1000 - Date.now()));
    const timeout = setTimeout(() => {
      const now = Date.now() / 1000;
      setItems((current) => current.filter((item) => item.expires_at === null || item.expires_at > now));
      setIssued((current) => (current?.expires_at != null && current.expires_at <= now ? null : current));
    }, delay);
    return () => clearTimeout(timeout);
  }, [items]);

  async function issueCredential() {
    setPending('issue');
    setError('');
    try {
      const { token, ...summary } = await api.issueHubQueryCredential(ttlDays === 'unlimited' ? null : ttlDays);
      setIssued({ ...summary, token });
      setCopiedToken(false);
      setItems((current) => [summary, ...current.filter((item) => item.id !== summary.id)]);
      toast('查询凭证已生成，请及时复制保存', 'check');
    } catch (err) {
      if (err.code === 'query_credential_exists') {
        setError(`当前账号有效查询凭证已达上限（最多 ${MAX_QUERY_CREDENTIALS} 个），请先销毁不需要的凭证再生成`);
        await refreshCredentials();
      } else setError(err.message || '生成查询凭证失败');
    } finally {
      setPending('');
    }
  }

  async function revokeCredential(id) {
    setPending(id);
    setError('');
    try {
      await api.revokeHubQueryCredential(id);
      setItems((current) => current.filter((item) => item.id !== id));
      setIssued((current) => (current?.id === id ? null : current));
      toast('查询凭证已销毁', 'check');
    } catch (err) {
      setError(err.message || '销毁查询凭证失败，请重试');
    } finally {
      setPending('');
    }
  }

  const handleCopyIssuedToken = () => {
    if (!issued?.token) return;
    copyText(issued.token, '查询凭证复制成功，请妥善保存');
    setCopiedToken(true);
    setTimeout(() => setCopiedToken(false), 1800);
  };

  const paths = hubPackageCurlPaths(packageItem?.ontology_id, release?.release_id);
  const queryToken = issued?.token;
  const hasCredential = Boolean(queryToken);
  const issueDisabled = Boolean(pending) || items.length >= MAX_QUERY_CREDENTIALS;
  const placeholder = !hasCredential && items.length > 0 ? EXISTING_CREDENTIAL_PLACEHOLDER : undefined;
  let accountCommand = '';
  let versionsCommand = '';
  let releaseCommand = '';
  let generationError = '';
  try {
    const command = (path) => buildHubCurlCommand({ origin: targetOrigin, path, queryToken, placeholder });
    accountCommand = command(paths.account);
    if (paths.versions) versionsCommand = command(paths.versions);
    if (paths.release) releaseCommand = command(paths.release);
  } catch (err) {
    generationError = err.message || '无法生成查询命令';
  }
  return <Space direction="vertical" size="large" style={{ width: '100%' }}>
      <Space direction="vertical" size="small" style={{ width: '100%' }}>
        <Space wrap>
          <label htmlFor="hub-query-ttl">凭证有效期</label>
          <Select id="hub-query-ttl" value={ttlDays} options={ttlOptions} onChange={setTtlDays}
            style={{ minWidth: 104 }} disabled={issueDisabled} />
          <Button type="primary" loading={pending === 'issue'} disabled={issueDisabled}
            onClick={issueCredential}>生成查询凭证</Button>
          <Button loading={pending === 'list'} disabled={Boolean(pending)}
            onClick={() => refreshCredentials()}>刷新列表</Button>
          <Typography.Text type="secondary">
            已有效 {items.length} / {MAX_QUERY_CREDENTIALS} 个
          </Typography.Text>
        </Space>
        <Typography.Text type="secondary">
          每个账号最多可同时持有 {MAX_QUERY_CREDENTIALS} 个有效查询凭证；明文仅在生成时展示一次，请妥善保存，销毁后已复制的命令会立即失效。
        </Typography.Text>
        {issued?.token && <Alert
          type="warning"
          showIcon
          message="请立即复制并妥善保存该查询凭证，关闭弹框或刷新页面后将不再显示明文"
          description={<div className="hub-issued-token-row">
            <Input className="hub-issued-token-input" readOnly value={issued.token}
              onFocus={(event) => event.target.select()} />
            <Button type="primary" icon={<Copy size={14} />} onClick={handleCopyIssuedToken}>
              {copiedToken ? '已复制' : '一键复制凭证'}
            </Button>
          </div>}
        />}
        {error && <Typography.Text type="danger" role="alert">{error}</Typography.Text>}
        {items.map((item) => <Space key={item.id} wrap>
          <Typography.Text>
            凭证 {item.id.slice(-8)} · {item.expires_at === null ? '无限制' : `${new Date(item.expires_at * 1000).toLocaleString()} 到期`}
          </Typography.Text>
          {issued?.id === item.id && <Tag color="blue">当前命令使用中</Tag>}
          <Button size="small" danger loading={pending === item.id} disabled={Boolean(pending)}
            aria-label={`销毁凭证 ${item.id.slice(-8)}`} onClick={() => revokeCredential(item.id)}>销毁</Button>
        </Space>)}
      </Space>
      <div className="hub-curl-target">
        <div className="hub-curl-target-label">
          <Typography.Text strong>目标服务地址</Typography.Text>
          <Tooltip
            styles={{ root: { maxWidth: 420 } }}
            title={<div className="hub-curl-help-tip">
              <div>• 跨机器调用时，将地址改为部署机可达的 IP/域名和端口（本地仅监听 127.0.0.1 时需先开放外部访问）。</div>
              <div>• 前两个列表接口支持分页（默认无需参数），示例：<code>/api/hub/packages?offset=20&amp;limit=20</code>。</div>
              {!hasCredential && items.length > 0 && (
                <div>• 当前已有 {items.length} 个有效凭证，服务端不保存明文；请填入已保存的凭证，或重新生成（最多 {MAX_QUERY_CREDENTIALS} 个）/ 销毁旧凭证。</div>
              )}
            </div>}
          >
            <span className="hub-curl-help-icon" role="img" aria-label="调用说明" tabIndex={0}>
              <CircleHelp size={15} />
            </span>
          </Tooltip>
        </div>
        <Input value={targetOrigin} onChange={(event) => setTargetOrigin(event.target.value)}
          placeholder="https://service.example.net" spellCheck={false} autoComplete="off" />
      </div>
      {generationError && <Typography.Text type="danger">{generationError}</Typography.Text>}
      {!generationError && <>
        <CurlCommandSection title="当前账号知识包列表" hasCredential={hasCredential}
          description="仅查询当前账号已获授权的知识包及其当前摘要版本，包括共享包；不返回每个包的全部版本。" command={accountCommand}
          onOpenDoc={() => setActiveDoc(HUB_QUERY_API_DOCS.account)} />
        {paths.versions ? <CurlCommandSection title="指定知识包的版本列表" hasCredential={hasCredential}
          description={`知识包：${packageItem.name || packageItem.ontology_id}（${packageItem.ontology_id}）；列出该包的全部正式版本及发布回执。`}
          command={versionsCommand}
          onOpenDoc={() => setActiveDoc(HUB_QUERY_API_DOCS.versions)} /> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
          description="先选择一个知识包，再查看该知识包的版本列表 Curl" />}
        {paths.release ? <CurlCommandSection title="指定版本的详细信息" hasCredential={hasCredential}
          description={`版本：${release.version || release.release_id}（${release.release_id}）；查询发布时间、发布人、上一版、Base、变化摘要和统计。`}
          command={releaseCommand}
          onOpenDoc={() => setActiveDoc(HUB_QUERY_API_DOCS.release)} /> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
          description="再选择一个版本，即可查看指定版本详细信息的 Curl" />}
      </>}
      <ApiDocModal doc={activeDoc} onClose={() => setActiveDoc(null)} />
    </Space>;
}

export default function HubPackageCurlDialog({ open, packageItem, release, onClose }) {
  return <Modal title="查询接口调用" rootClassName="hub-curl-modal" centered zIndex={1100} destroyOnHidden
    open={open} onCancel={onClose} width={900}
    footer={<Button onClick={onClose}>关闭</Button>}>
    {open && <HubCurlContent packageItem={packageItem} release={release} />}
  </Modal>;
}
