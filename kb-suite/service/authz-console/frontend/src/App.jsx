import {
  Alert,
  Button,
  Card,
  Checkbox,
  Divider,
  Input,
  Layout,
  Modal,
  Radio,
  Select,
  Space,
  Table,
  Tag,
  Typography,
  message,
} from 'antd';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import ArchitectureDiagram from './components/ArchitectureDiagram.jsx';
import { api } from './lib/api.js';
import {
  DEFAULT_CURL_NOTE,
  clearTestResultsState,
  formatAccessDecision,
  formatIdentityText,
  formatLocalTime,
  getIdentityPanelState,
  getPresetSummaryInfo,
  mergeBackendKbs,
} from './lib/format.js';
import { ACCENTS, LIGHT, STATUS } from './theme.js';

const { Header, Content } = Layout;
const { Text } = Typography;

function StatusTag({ ok, okText, badText }) {
  return (
    <Tag
      style={{
        marginInlineEnd: 0,
        color: '#ffffff',
        backgroundColor: ok ? STATUS.success : STATUS.error,
        borderColor: ok ? STATUS.success : STATUS.error,
      }}
    >
      {ok ? okText : badText}
    </Tag>
  );
}

function RoleTag({ role }) {
  const isNone = !role || role === '无';
  const isHigh = role === '所有者' || role === '管理员' || role === '创建者';
  const bg = isNone ? LIGHT.subtle : (isHigh ? ACCENTS.blue.soft : '#ecfdf5');
  const color = isNone ? LIGHT.text3 : (isHigh ? ACCENTS.blue.strong : STATUS.success);
  const border = isNone ? LIGHT.border : (isHigh ? ACCENTS.blue.muted : '#a7f3d0');
  return (
    <Tag style={{ marginInlineEnd: 0, backgroundColor: bg, color, borderColor: border }}>
      {role || '无'}
    </Tag>
  );
}

function CallSummary({ title, call }) {
  if (!call) return null;
  return (
    <div style={{ marginBottom: 8 }}>
      <Space wrap size="small">
        <Text strong>{title}：</Text>
        <StatusTag ok={call.ok} okText={`HTTP ${call.status}`} badText={`HTTP ${call.status}`} />
        {call.error_code ? (
          <Tag
            style={{
              marginInlineEnd: 0,
              color: '#ffffff',
              backgroundColor: STATUS.warning,
              borderColor: STATUS.warning,
            }}
          >
            错误码：{call.error_code}
          </Tag>
        ) : null}
      </Space>
      {call.explanation ? (
        <div style={{ marginTop: 4 }}>
          <Text type="secondary">{call.explanation}</Text>
        </div>
      ) : null}
      {call.error_message ? (
        <div style={{ marginTop: 2 }}>
          <Text type="secondary">原始错误消息：{call.error_message}</Text>
        </div>
      ) : null}
    </div>
  );
}

function ResultMeta({ identity, executedAt }) {
  return (
    <div className="result-meta">
      执行身份：{formatIdentityText(identity)} ｜ 执行时间：{formatLocalTime(executedAt)}
    </div>
  );
}

export default function App() {
  const [statusData, setStatusData] = useState(null);
  const [statusLoading, setStatusLoading] = useState(false);
  const [statusError, setStatusError] = useState('');

  const [identity, setIdentity] = useState(null);
  const [identityModeChoice, setIdentityModeChoice] = useState('anonymous');
  const [authConfigured, setAuthConfigured] = useState(false);
  const [presets, setPresets] = useState([]);
  const [presetsError, setPresetsError] = useState('');
  const [selectedPreset, setSelectedPreset] = useState(undefined);
  const [presetSummaryState, setPresetSummaryState] = useState({
    loading: false,
    configured: true,
    accounts: {},
    error: '',
  });
  const [manualUser, setManualUser] = useState('');
  const [manualPass, setManualPass] = useState('');
  const [loginBusy, setLoginBusy] = useState(false);
  const [loginMsg, setLoginMsg] = useState('');

  const [backends, setBackends] = useState([]);
  const [backendsLoading, setBackendsLoading] = useState(false);
  const [backendsError, setBackendsError] = useState('');
  const [selectedBackendId, setSelectedBackendId] = useState(null);
  const [overview, setOverview] = useState(null);
  const [overviewLoading, setOverviewLoading] = useState(false);
  const [overviewError, setOverviewError] = useState('');

  const [kbIdInput, setKbIdInput] = useState('');
  const [searchQuery, setSearchQuery] = useState('');
  const [testResults, setTestResults] = useState(clearTestResultsState);
  const [readBusy, setReadBusy] = useState(false);
  const [writeBusy, setWriteBusy] = useState(false);
  const [searchBusy, setSearchBusy] = useState(false);

  const [curlInfo, setCurlInfo] = useState(null);

  const [logOnlyUser, setLogOnlyUser] = useState(false);
  const [logOnlyUnauth, setLogOnlyUnauth] = useState(false);
  const [logState, setLogState] = useState({ configured: true, items: [], note: '', error: '' });
  const [logLoading, setLogLoading] = useState(false);

  const [archCollapsed, setArchCollapsed] = useState(false);
  const [latestTrace, setLatestTrace] = useState(null);
  const [traceVersion, setTraceVersion] = useState(0);

  const kbTestRef = useRef(null);
  const logFilterRef = useRef({ onlyUser: false, onlyUnauth: false });
  logFilterRef.current = { onlyUser: logOnlyUser, onlyUnauth: logOnlyUnauth };

  const pushTrace = useCallback((trace) => {
    if (!trace) return;
    setLatestTrace(trace);
    setTraceVersion((v) => v + 1);
  }, []);

  const clearKbResults = useCallback(() => {
    setTestResults(clearTestResultsState());
  }, []);

  const refreshStatus = useCallback(async () => {
    setStatusLoading(true);
    setStatusError('');
    try {
      const data = await api('status');
      setStatusData(data);
    } catch (err) {
      setStatusError(err.message);
    } finally {
      setStatusLoading(false);
    }
  }, []);

  const refreshPresetSummaries = useCallback(async () => {
    setPresetSummaryState((prev) => ({ ...prev, loading: true, error: '' }));
    try {
      const data = await api('identity/presets-summary');
      setPresetSummaryState({
        loading: false,
        configured: Boolean(data.configured),
        accounts: data.accounts || {},
        error: data.error || '',
      });
    } catch (err) {
      setPresetSummaryState({
        loading: false,
        configured: false,
        accounts: {},
        error: err.message,
      });
    }
  }, []);

  const refreshIdentity = useCallback(async () => {
    const data = await api('identity');
    setIdentity(data.current);
    setIdentityModeChoice(data.current?.mode === 'user' ? 'user' : 'anonymous');
    setAuthConfigured(Boolean(data.auth_configured));
    setPresets(data.presets || []);
    setPresetsError(data.presets_error || '');
    setSelectedPreset((prev) => {
      if (prev && (data.presets || []).some((acc) => acc.username === prev)) return prev;
      if (data.current?.mode === 'user' && (data.presets || []).some((acc) => acc.username === data.current.username)) {
        return data.current.username;
      }
      return data.presets && data.presets.length ? data.presets[0].username : undefined;
    });
  }, []);

  const refreshAccessLog = useCallback(async (override) => {
    const onlyUser = override ? override.onlyUser : logFilterRef.current.onlyUser;
    const onlyUnauth = override ? override.onlyUnauth : logFilterRef.current.onlyUnauth;
    const params = new URLSearchParams({ limit: '20' });
    if (onlyUser) params.set('only_current_user', 'true');
    if (onlyUnauth) params.set('only_unauthenticated', 'true');
    setLogLoading(true);
    try {
      const data = await api(`access-log?${params.toString()}`);
      setLogState({
        configured: Boolean(data.configured),
        items: data.items || [],
        note: data.note || '',
        error: data.error || '',
      });
    } catch (err) {
      setLogState({ configured: true, items: [], note: '', error: err.message });
    } finally {
      setLogLoading(false);
    }
  }, []);

  const refreshBackends = useCallback(async () => {
    setBackendsLoading(true);
    setBackendsError('');
    try {
      const data = await api('backends');
      setBackends(data.items || []);
      if (!(data.items || []).length && data.call && data.call.explanation) {
        setBackendsError(data.call.explanation);
      }
    } catch (err) {
      setBackends([]);
      setBackendsError(err.message);
    } finally {
      setBackendsLoading(false);
    }
  }, []);

  const loadBackendOverview = useCallback(async (backendId, opts = {}) => {
    const { preserveTrace = false } = opts;
    setSelectedBackendId(backendId);
    setOverviewLoading(true);
    setOverviewError('');
    try {
      const data = await api(`backends/${encodeURIComponent(backendId)}/overview`);
      setOverview(data);
      if (data.call && data.call.curl) {
        setCurlInfo(data.call.curl);
      }
      if (!preserveTrace && data.trace) {
        pushTrace(data.trace);
      }
    } catch (err) {
      setOverview(null);
      setOverviewError(err.message);
    } finally {
      setOverviewLoading(false);
      await refreshAccessLog();
    }
  }, [refreshAccessLog, pushTrace]);

  const afterIdentityChanged = useCallback(async () => {
    clearKbResults();
    await refreshBackends();
    if (selectedBackendId) {
      await loadBackendOverview(selectedBackendId, { preserveTrace: true });
    } else {
      await refreshAccessLog();
    }
  }, [clearKbResults, refreshBackends, selectedBackendId, loadBackendOverview, refreshAccessLog]);

  useEffect(() => {
    Promise.all([
      refreshStatus(),
      refreshIdentity(),
      refreshPresetSummaries(),
      refreshBackends(),
      refreshAccessLog(),
    ]);
  }, [refreshStatus, refreshIdentity, refreshPresetSummaries, refreshBackends, refreshAccessLog]);

  const handlePresetLogin = async () => {
    if (!selectedPreset) return;
    setLoginBusy(true);
    setLoginMsg('正在切换...');
    try {
      const res = await api('identity/login', { preset: selectedPreset });
      setIdentity(res.current);
      setIdentityModeChoice('user');
      setLoginMsg('已切换身份。');
      if (res.trace) pushTrace(res.trace);
      await afterIdentityChanged();
    } catch (err) {
      setLoginMsg(err.message);
    } finally {
      setLoginBusy(false);
    }
  };

  const handleAnonymous = async () => {
    setLoginBusy(true);
    setLoginMsg('正在切换...');
    try {
      const res = await api('identity/login', { anonymous: true });
      setIdentity(res.current);
      setIdentityModeChoice('anonymous');
      setLoginMsg('已切换为不带用户令牌。');
      if (res.trace) pushTrace(res.trace);
      await afterIdentityChanged();
    } catch (err) {
      setLoginMsg(err.message);
    } finally {
      setLoginBusy(false);
    }
  };

  const handleIdentityModeChange = async (evt) => {
    const nextMode = evt.target.value;
    setIdentityModeChoice(nextMode);
    if (nextMode === 'anonymous') {
      if (identity?.mode !== 'anonymous') {
        await handleAnonymous();
      } else {
        setLoginMsg('');
      }
    } else {
      setLoginMsg(identity?.mode === 'user' ? '' : '请选择预设账号并点击“切换预设账号”，或下方手工登录。');
    }
  };

  const handleManualLogin = async (evt) => {
    evt.preventDefault();
    setLoginBusy(true);
    setLoginMsg('正在登录...');
    try {
      const res = await api('identity/login', {
        username: manualUser,
        password: manualPass,
      });
      setManualPass('');
      setIdentity(res.current);
      setIdentityModeChoice('user');
      setLoginMsg('登录成功。');
      if (res.trace) pushTrace(res.trace);
      await afterIdentityChanged();
    } catch (err) {
      setLoginMsg(err.message);
    } finally {
      setLoginBusy(false);
    }
  };

  const selectKbForTest = useCallback((kbId) => {
    setKbIdInput((prev) => {
      if (prev.trim() !== kbId) {
        clearKbResults();
      }
      return kbId;
    });
    kbTestRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }, [clearKbResults]);

  const handleKbInputChange = (evt) => {
    setKbIdInput(evt.target.value);
    clearKbResults();
  };

  const runReadTest = async () => {
    const kbId = kbIdInput.trim();
    if (!kbId) {
      message.warning('请先选择或输入一个库 ID。');
      return;
    }
    setReadBusy(true);
    try {
      const data = await api(`kbs/${encodeURIComponent(kbId)}/read`);
      setTestResults((prev) => ({ ...prev, read: { ok: true, data } }));
      if (data.documents && data.documents.curl) {
        setCurlInfo(data.documents.curl);
      }
      if (data.trace) pushTrace(data.trace);
    } catch (err) {
      setTestResults((prev) => ({
        ...prev,
        read: { ok: false, error: err.message, identity, executedAt: new Date().toISOString() },
      }));
    } finally {
      setReadBusy(false);
      await refreshAccessLog();
    }
  };

  const executeWriteTest = async (kbId) => {
    setWriteBusy(true);
    try {
      const data = await api(`kbs/${encodeURIComponent(kbId)}/write-test`, { confirm: true });
      setTestResults((prev) => ({ ...prev, write: { ok: true, data } }));
      const nextCurl = (data.delete && data.delete.curl) || (data.upload && data.upload.curl);
      if (nextCurl) setCurlInfo(nextCurl);
      if (data.trace) pushTrace(data.trace);
    } catch (err) {
      setTestResults((prev) => ({
        ...prev,
        write: { ok: false, error: err.message, identity, executedAt: new Date().toISOString() },
      }));
    } finally {
      setWriteBusy(false);
      await refreshAccessLog();
    }
  };

  const runWriteTest = () => {
    const kbId = kbIdInput.trim();
    if (!kbId) {
      message.warning('请先选择或输入一个库 ID。');
      return;
    }
    Modal.confirm({
      title: '确认执行写入并删除测试',
      content: `即将在知识库 ${kbId} 中上传一条极短的测试文本并在成功后立刻删除。这会在库里短暂新增一个文档，是否继续？`,
      okText: '继续执行',
      cancelText: '取消',
      okButtonProps: { danger: true },
      onOk: () => executeWriteTest(kbId),
    });
  };

  const runSearch = async (allKbs) => {
    const query = searchQuery.trim();
    if (!query) {
      message.warning('请输入检索问题。');
      return;
    }
    const kbId = allKbs ? null : kbIdInput.trim();
    if (!allKbs && !kbId) {
      message.warning('请先选择或输入一个库 ID，或点击“全部库检索”。');
      return;
    }
    setSearchBusy(true);
    try {
      const data = await api('search', { query, kb_id: kbId });
      if (data.curl) setCurlInfo(data.curl);
      if (data.trace) pushTrace(data.trace);
      setTestResults((prev) => ({
        ...prev,
        search: {
          ok: true,
          title: allKbs ? '全部库检索 POST /v1/search' : `单库检索 (${kbId}) POST /v1/search`,
          data,
        },
      }));
    } catch (err) {
      setTestResults((prev) => ({
        ...prev,
        search: { ok: false, error: err.message, identity, executedAt: new Date().toISOString() },
      }));
    } finally {
      setSearchBusy(false);
      await refreshAccessLog();
    }
  };

  const copyCurl = async () => {
    if (!curlInfo || !curlInfo.command) return;
    try {
      await navigator.clipboard.writeText(curlInfo.command);
      message.success('已复制 curl 命令。');
    } catch {
      message.error('复制失败，请手动选中命令文本复制。');
    }
  };

  const gw = statusData?.gateway;
  const az = statusData?.authz;
  const sy = statusData?.sync;
  const gatewayMode = gw?.authz_mode || null;

  const identityPanel = useMemo(
    () => getIdentityPanelState(identityModeChoice, identity, gatewayMode),
    [identityModeChoice, identity, gatewayMode],
  );

  const selectedPresetInfo = useMemo(
    () => getPresetSummaryInfo(selectedPreset, presetSummaryState),
    [selectedPreset, presetSummaryState],
  );

  const presetOptions = useMemo(
    () => presets.map((acc) => {
      const info = getPresetSummaryInfo(acc.username, presetSummaryState);
      const displayName = acc.label && acc.label !== acc.username
        ? `${acc.label} (${acc.username})`
        : acc.username;
      return {
        value: acc.username,
        label: displayName,
        summary: info.summary,
      };
    }),
    [presets, presetSummaryState],
  );

  const backendColumns = useMemo(() => [
    { title: '后端 ID', dataIndex: 'id', key: 'id', className: 'nowrap' },
    { title: '名称', dataIndex: 'label', key: 'label' },
    {
      title: '状态',
      key: 'healthy',
      render: (_, row) => (
        <Space size="small">
          <StatusTag ok={row.healthy} okText="可用" badText="不可用" />
          {!row.healthy && row.error ? <Text type="secondary">{row.error}</Text> : null}
        </Space>
      ),
    },
    {
      title: '用户鉴权',
      key: 'authz',
      render: (_, row) => (
        row.authz
          ? '是（按用户鉴权）'
          : (row.authz_known ? '否' : '未知（未挂载清单）')
      ),
    },
    {
      title: '操作',
      key: 'action',
      className: 'nowrap',
      render: (_, row) => (
        <Button
          type={selectedBackendId === row.id ? 'primary' : 'default'}
          onClick={() => loadBackendOverview(row.id)}
        >
          {selectedBackendId === row.id ? '已选中' : '查看该后端'}
        </Button>
      ),
    },
  ], [selectedBackendId, loadBackendOverview]);

  const mergedKbRows = useMemo(() => {
    if (!overview) return [];
    return mergeBackendKbs(overview.kbs, overview.matrix?.rows);
  }, [overview]);

  const kbMatrixColumns = useMemo(() => {
    const cols = [
      {
        title: '知识库',
        key: 'kb',
        width: 260,
        render: (_, row) => (
          <div>
            <div className="kb-name-cell">{row.kb_name}</div>
            <div className="kb-id-cell">{row.kb_id}</div>
          </div>
        ),
      },
    ];
    if (overview?.authz) {
      cols.push({
        title: '网关列表可见',
        key: 'visible',
        align: 'center',
        width: 112,
        render: (_, row) => (
          <StatusTag ok={row.visible} okText="可见" badText="不可见" />
        ),
      });
      for (const act of (overview.matrix?.actions || [])) {
        cols.push({
          title: act.label,
          key: act.id,
          align: 'center',
          width: 78,
          render: (_, row) => {
            if (!row.decisions) return <Text type="secondary">-</Text>;
            const allowed = Boolean(row.decisions[act.id]);
            return <StatusTag ok={allowed} okText="允许" badText="拒绝" />;
          },
        });
      }
    }
    cols.push({
      title: '操作',
      key: 'op',
      className: 'nowrap',
      width: 104,
      render: (_, row) => (
        <Button size="small" onClick={() => selectKbForTest(row.kb_id)}>选中测试</Button>
      ),
    });
    return cols;
  }, [overview, selectKbForTest]);

  const curlHeaderColumns = useMemo(() => [
    { title: '请求头', dataIndex: 'name', key: 'name', className: 'nowrap' },
    { title: '示例值', dataIndex: 'value', key: 'value', className: 'nowrap' },
    { title: '说明', dataIndex: 'note', key: 'note' },
  ], []);

  const accessLogColumns = useMemo(() => [
    {
      title: '时间',
      key: 'time',
      width: 164,
      className: 'nowrap',
      render: (_, row) => (row.created_at ? formatLocalTime(row.created_at) : (row.created_at_local || '-')),
    },
    { title: '端点', dataIndex: 'endpoint', key: 'endpoint', width: 124, render: (v) => v || '-' },
    {
      title: '主体',
      key: 'subject',
      render: (_, row) => `${row.subject_type || ''}:${row.subject_id || ''}`,
    },
    { title: '动作', dataIndex: 'action', key: 'action', render: (v) => v || '-' },
    {
      title: '资源',
      key: 'resource',
      render: (_, row) => row.resource_id || row.resource_type || '-',
    },
    {
      title: '判定',
      key: 'decision',
      width: 118,
      className: 'nowrap',
      render: (_, row) => {
        if (row.decision === true) return <StatusTag ok okText="允许" badText="拒绝" />;
        if (row.decision === false) return <StatusTag ok={false} okText="允许" badText="拒绝" />;
        return <span>{formatAccessDecision(row)}</span>;
      },
    },
    {
      title: '操作名 / 模式',
      key: 'op_mode',
      render: (_, row) => [row.operation, row.mode].filter(Boolean).join(' / ') || '-',
    },
  ], []);

  const syncSummary = useMemo(() => {
    if (!sy) return '加载中';
    if (!sy.configured) return '未配置';
    if (!sy.available) return '读取失败';
    const parts = [
      sy.enabled ? '已启用' : '未启用',
      `最近一轮：${sy.finished_at ? formatLocalTime(sy.finished_at) : '暂无'}`,
      `自检差异：${sy.differences ?? '暂无'}`,
    ];
    if (sy.error) parts.push(`错误：${sy.error.stage || ''} ${sy.error.reason || ''}`);
    return parts.join('，');
  }, [sy]);

  const logNoteText = useMemo(() => {
    if (!logState.configured) return '未配置（需要权限服务地址和 admin 密钥）。';
    if (logState.error) return logState.error;
    if (logState.note) return logState.note;
    if (!logState.items.length) return '暂无符合条件的访问记录。';
    return `共显示 ${logState.items.length} 条记录（已排除 sync:compare 自检）。`;
  }, [logState]);

  const section2EnforceHint = useMemo(() => {
    if (gatewayMode === 'enforce') {
      return '当前网关处于 enforce 模式：带用户令牌时，网关仅返回该用户有查看权限的知识库（下方矩阵中“不可见”的库来自受保护后端目录与权限判定对比）；不带用户令牌时，受保护后端会被拦截（401）并在本次列库中标记为不可用。';
    }
    if (gatewayMode === 'shadow') {
      return '当前网关处于 shadow 模式：网关会向权限服务做影子判定并记录访问日志，但不会拦截请求，列表仍展示后端全部知识库。';
    }
    if (gatewayMode === 'off') {
      return '当前网关处于 off 模式：网关不做用户鉴权，直接透传后端知识库列表。';
    }
    return '';
  }, [gatewayMode]);

  const section3EnforceHint = useMemo(() => {
    if (gatewayMode === 'enforce') {
      return '当前处于 enforce 模式：无权读/写/检索的库会被网关直接拦截（单库无权返回 404，缺少用户令牌返回 401；全部库检索仅返回有检索权限的库）。';
    }
    if (gatewayMode === 'shadow') {
      return '当前处于 shadow 模式：读/写/检索不会因权限被拦截，但每次调用都会在权限服务访问记录中留下判定结果。';
    }
    return '';
  }, [gatewayMode]);

  return (
    <Layout className="console-layout">
      <Header className="console-header">
        <div className="console-header-inner">
          <div className="console-brand-row">
            <span className="console-brand">知识库权限验收台</span>
            <Space wrap size="middle">
              <span>
                kb-gateway：
                <Text strong>
                  {!gw ? '加载中' : (!gw.configured ? '未配置' : (gw.healthy ? '正常' : '不可用'))}
                </Text>
              </span>
              <span>
                网关模式：
                <Tag
                  style={{
                    marginInlineEnd: 0,
                    color: '#ffffff',
                    backgroundColor: gatewayMode === 'enforce'
                      ? STATUS.error
                      : (gatewayMode === 'shadow' ? STATUS.warning : LIGHT.text3),
                    borderColor: 'transparent',
                  }}
                >
                  {!gw ? '加载中' : (gw.authz_mode || '未知')}
                </Tag>
              </span>
              <span>
                权限服务：
                <Text strong>
                  {!az ? '加载中' : (!az.configured ? '未配置' : (az.healthy ? '正常' : '不可用'))}
                </Text>
              </span>
              <span>
                WeKnora 同步：<Text strong>{syncSummary}</Text>
              </span>
              <Button size="small" loading={statusLoading} onClick={refreshStatus}>
                刷新状态
              </Button>
            </Space>
          </div>
          <Alert
            type="warning"
            showIcon
            banner
            message="验收工具，只给运维人员在本机使用。服务密钥与用户令牌仅保存在服务端，不会返回到浏览器。"
          />
          {statusError ? <Text type="danger">{statusError}</Text> : null}
          {gw?.mode_explanation ? <Text type="secondary">{gw.mode_explanation}</Text> : null}
        </div>
      </Header>

      <Content className="console-content">
        <div className={`console-workspace ${archCollapsed ? 'is-arch-collapsed' : ''}`}>
          <aside className={`console-arch-aside ${archCollapsed ? 'is-collapsed' : ''}`}>
            <Card
              size="small"
              className="arch-card"
              title={archCollapsed ? '链路图' : '动态架构与调用链路'}
              extra={
                <Button
                  size="small"
                  onClick={() => setArchCollapsed((v) => !v)}
                >
                  {archCollapsed ? '展开' : '折叠'}
                </Button>
              }
            >
              {archCollapsed ? (
                <div className="arch-collapsed-body">
                  <Text type="secondary">架构图已折叠，点击“展开”查看实时调用链路。</Text>
                </div>
              ) : (
                <ArchitectureDiagram
                  identity={identity}
                  gatewayMode={gatewayMode}
                  backends={backends}
                  selectedBackendId={selectedBackendId}
                  trace={latestTrace}
                  traceVersion={traceVersion}
                />
              )}
            </Card>
          </aside>

          <main className="console-main-column">
            <Card
              title={
                <Space size="small" wrap>
                  <span>1. 当前身份</span>
                  <Tag
                    color={identityPanel.activeIsUser ? 'blue' : 'orange'}
                    style={{ marginInlineEnd: 0, fontWeight: 600 }}
                  >
                    {identity ? identityPanel.activeTagText : '当前：加载中'}
                  </Tag>
                </Space>
              }
              size="small"
            >
              <Space direction="vertical" style={{ width: '100%' }} size="middle">
                <div>
                  <Radio.Group
                    optionType="button"
                    buttonStyle="solid"
                    value={identityModeChoice}
                    onChange={handleIdentityModeChange}
                    disabled={loginBusy}
                  >
                    <Radio.Button value="user" disabled={!authConfigured}>
                      以平台用户身份调用（带用户令牌）
                    </Radio.Button>
                    <Radio.Button value="anonymous">
                      不带用户令牌（模拟还没改造的调用方）
                    </Radio.Button>
                  </Radio.Group>
                </div>

                {identityPanel.isAnonymousSelected ? (
                  <Alert
                    type="warning"
                    showIcon
                    message={identityPanel.anonymousHint}
                  />
                ) : identity?.mode === 'user' && identity.expires_at ? (
                  <Text type="secondary">
                    当前已登录平台用户 <Text strong>{formatIdentityText(identity)}</Text>，令牌过期时间：{formatLocalTime(identity.expires_at)}
                  </Text>
                ) : (
                  <Text type="secondary">
                    尚未登录平台用户。请在下方选择预设账号后点击“切换预设账号”，或手工输入用户名密码登录。
                  </Text>
                )}

                <div className={`account-select-area ${identityPanel.accountAreaDisabled ? 'is-disabled' : ''}`}>
                  <Space direction="vertical" style={{ width: '100%' }} size="small">
                    <Space wrap align="center">
                      <Text strong>预设账号</Text>
                      <Select
                        style={{ width: 420, maxWidth: '100%' }}
                        value={selectedPreset}
                        onChange={setSelectedPreset}
                        disabled={identityPanel.accountAreaDisabled || !presets.length}
                        placeholder="未配置预设账号"
                        options={presetOptions}
                        optionLabelProp="label"
                        popupMatchSelectWidth={false}
                        optionRender={(option) => (
                          <div className="preset-option-row">
                            <div className="preset-option-title">{option.data.label}</div>
                            <div className="preset-option-summary">{option.data.summary}</div>
                          </div>
                        )}
                      />
                      <Button
                        type="primary"
                        loading={loginBusy}
                        disabled={identityPanel.accountAreaDisabled || !authConfigured || !presets.length}
                        onClick={handlePresetLogin}
                      >
                        切换预设账号
                      </Button>
                      <Button
                        size="small"
                        loading={presetSummaryState.loading}
                        disabled={identityPanel.accountAreaDisabled}
                        onClick={refreshPresetSummaries}
                      >
                        刷新角色摘要
                      </Button>
                    </Space>

                    {selectedPreset && presets.length ? (
                      <div className="preset-preview-box">
                        <div className="preset-preview-header">
                          <Text strong>预览所选账号权限（{selectedPreset}）</Text>
                          <Text type="secondary">{selectedPresetInfo.summary}</Text>
                        </div>
                        {selectedPresetInfo.kbs.length ? (
                          <div className="preset-kb-grid">
                            {selectedPresetInfo.kbs.map((kb) => (
                              <div key={kb.kb_id} className="preset-kb-item">
                                <span className="preset-kb-name" title={kb.kb_id}>{kb.kb_name}</span>
                                <RoleTag role={kb.highest_role} />
                              </div>
                            ))}
                          </div>
                        ) : null}
                      </div>
                    ) : null}

                    {!authConfigured ? (
                      <Text type="secondary">未配置 auth-server 地址，只能使用“不带用户令牌”身份。</Text>
                    ) : presetsError ? (
                      <Text type="secondary">预设账号文件提示：{presetsError}</Text>
                    ) : null}

                    <Divider style={{ margin: '8px 0' }} />

                    <form onSubmit={handleManualLogin}>
                      <Space wrap>
                        <Text strong>手工登录</Text>
                        <Input
                          style={{ width: 190 }}
                          placeholder="auth-server 用户名"
                          autoComplete="username"
                          disabled={identityPanel.accountAreaDisabled || !authConfigured}
                          value={manualUser}
                          onChange={(e) => setManualUser(e.target.value)}
                        />
                        <Input.Password
                          style={{ width: 190 }}
                          placeholder="密码"
                          autoComplete="current-password"
                          disabled={identityPanel.accountAreaDisabled || !authConfigured}
                          value={manualPass}
                          onChange={(e) => setManualPass(e.target.value)}
                        />
                        <Button
                          type="primary"
                          htmlType="submit"
                          loading={loginBusy}
                          disabled={identityPanel.accountAreaDisabled || !authConfigured}
                        >
                          登录
                        </Button>
                        {loginMsg ? <Text type="secondary">{loginMsg}</Text> : null}
                      </Space>
                    </form>
                  </Space>
                </div>
              </Space>
            </Card>

            <Card
              title="2. 知识后端"
              size="small"
              extra={
                <Button size="small" loading={backendsLoading} onClick={refreshBackends}>
                  刷新后端
                </Button>
              }
            >
              {section2EnforceHint ? (
                <div style={{ marginBottom: 10 }}>
                  <Text type="secondary">{section2EnforceHint}</Text>
                </div>
              ) : null}

              <Table
                rowKey="id"
                size="small"
                pagination={false}
                loading={backendsLoading}
                columns={backendColumns}
                dataSource={backends}
                locale={{ emptyText: backendsError || '没有可用后端。' }}
                scroll={{ x: 'max-content' }}
              />

              {selectedBackendId ? (
                <div style={{ marginTop: 16 }}>
                  <Divider orientation="left" style={{ margin: '8px 0 12px' }}>
                    后端：{selectedBackendId}
                  </Divider>
                  {overviewError ? <Alert type="error" message={overviewError} style={{ marginBottom: 8 }} /> : null}
                  {overview?.unavailable ? (
                    <Alert
                      type="warning"
                      style={{ marginBottom: 8 }}
                      message={`该后端在本次列库中被网关拦截或不可用：code=${overview.unavailable.code || '-'}，${overview.unavailable.error || ''}`}
                    />
                  ) : null}
                  {overview?.matrix?.error ? (
                    <Alert type="error" message={overview.matrix.error} style={{ marginBottom: 8 }} />
                  ) : overview?.matrix?.note ? (
                    <div style={{ marginBottom: 8 }}>
                      <Text type="secondary">{overview.matrix.note}</Text>
                    </div>
                  ) : null}
                  <Table
                    rowKey="kb_id"
                    size="small"
                    pagination={false}
                    loading={overviewLoading}
                    columns={kbMatrixColumns}
                    dataSource={mergedKbRows}
                    locale={{
                      emptyText: overview?.call && !overview.call.ok
                        ? overview.call.explanation
                        : (gatewayMode === 'enforce'
                          ? '当前身份在 enforce 模式下对该后端没有可见知识库。'
                          : '当前身份在此后端没有可见知识库。'),
                    }}
                    scroll={{ x: 'max-content' }}
                  />
                </div>
              ) : null}
            </Card>

            <Card title="3. 按库测试与检索" size="small" ref={kbTestRef}>
              {section3EnforceHint ? (
                <div style={{ marginBottom: 10 }}>
                  <Text type="secondary">{section3EnforceHint}</Text>
                </div>
              ) : null}

              <Space wrap style={{ width: '100%' }}>
                <Text strong>目标库 ID</Text>
                <Input
                  style={{ width: 320 }}
                  placeholder="从上方选择，或手动输入库 ID（如 wk_xxx）"
                  value={kbIdInput}
                  onChange={handleKbInputChange}
                />
                <Button type="primary" loading={readBusy} onClick={runReadTest}>
                  读取库详情与文档列表
                </Button>
                <Button danger type="primary" loading={writeBusy} onClick={runWriteTest}>
                  上传测试文档再删除
                </Button>
              </Space>

              {testResults.read ? (
                <div className="result-box">
                  {testResults.read.ok ? (
                    <>
                      <ResultMeta
                        identity={testResults.read.data.identity}
                        executedAt={testResults.read.data.executed_at}
                      />
                      <CallSummary title="库详情 GET /v1/kbs/{id}" call={testResults.read.data.detail} />
                      {testResults.read.data.detail?.ok && testResults.read.data.detail.data ? (
                        <pre className="json-pre">
                          {JSON.stringify(testResults.read.data.detail.data, null, 2)}
                        </pre>
                      ) : null}
                      <Divider style={{ margin: '10px 0' }} />
                      <CallSummary
                        title="文档列表 GET /v1/kbs/{id}/documents"
                        call={testResults.read.data.documents}
                      />
                      {testResults.read.data.documents?.ok && testResults.read.data.documents.data ? (
                        <>
                          <Text type="secondary">
                            文档数量：{(testResults.read.data.documents.data.items || []).length}
                          </Text>
                          {(testResults.read.data.documents.data.items || []).length ? (
                            <pre className="json-pre">
                              {JSON.stringify(
                                (testResults.read.data.documents.data.items || []).slice(0, 10),
                                null,
                                2,
                              )}
                            </pre>
                          ) : null}
                        </>
                      ) : null}
                    </>
                  ) : (
                    <>
                      <ResultMeta
                        identity={testResults.read.identity}
                        executedAt={testResults.read.executedAt}
                      />
                      <Text type="danger">{testResults.read.error}</Text>
                    </>
                  )}
                </div>
              ) : null}

              {testResults.write ? (
                <div className="result-box">
                  {testResults.write.ok ? (
                    <>
                      <ResultMeta
                        identity={testResults.write.data.identity}
                        executedAt={testResults.write.data.executed_at}
                      />
                      <CallSummary
                        title="第 1 步：上传文本 POST /v1/kbs/{id}/documents/text"
                        call={testResults.write.data.upload}
                      />
                      {testResults.write.data.doc_id ? (
                        <div style={{ marginBottom: 8 }}>
                          <Text type="secondary">创建的临时文档 ID：{testResults.write.data.doc_id}</Text>
                        </div>
                      ) : null}
                      {testResults.write.data.delete ? (
                        <CallSummary
                          title="第 2 步：删除文档 DELETE /v1/documents/{doc_id}"
                          call={testResults.write.data.delete}
                        />
                      ) : (
                        <Text type="secondary">第 1 步未成功，跳过删除步骤。</Text>
                      )}
                    </>
                  ) : (
                    <>
                      <ResultMeta
                        identity={testResults.write.identity}
                        executedAt={testResults.write.executedAt}
                      />
                      <Text type="danger">{testResults.write.error}</Text>
                    </>
                  )}
                </div>
              ) : null}

              <Divider orientation="left" style={{ margin: '14px 0 10px' }}>
                检索测试
              </Divider>
              <Space wrap>
                <Input
                  style={{ width: 340 }}
                  placeholder="输入检索问题"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                />
                <Button type="primary" loading={searchBusy} onClick={() => runSearch(false)}>
                  在当前库检索
                </Button>
                <Button loading={searchBusy} onClick={() => runSearch(true)}>
                  全部库检索
                </Button>
              </Space>

              {testResults.search ? (
                <div className="result-box">
                  {testResults.search.ok ? (
                    <>
                      <ResultMeta
                        identity={testResults.search.data.identity}
                        executedAt={testResults.search.data.executed_at}
                      />
                      <CallSummary title={testResults.search.title} call={testResults.search.data} />
                      {testResults.search.data.ok && testResults.search.data.data ? (
                        <>
                          <div>
                            <Text>命中条数：{(testResults.search.data.data.items || []).length}</Text>
                          </div>
                          {(testResults.search.data.data.failed_backends || []).length ? (
                            <div>
                              <Text type="secondary">
                                失败或跳过后端：{JSON.stringify(testResults.search.data.data.failed_backends)}
                              </Text>
                            </div>
                          ) : null}
                          {(testResults.search.data.data.items || []).length ? (
                            <pre className="json-pre">
                              {JSON.stringify(
                                (testResults.search.data.data.items || []).slice(0, 10),
                                null,
                                2,
                              )}
                            </pre>
                          ) : null}
                        </>
                      ) : null}
                    </>
                  ) : (
                    <>
                      <ResultMeta
                        identity={testResults.search.identity}
                        executedAt={testResults.search.executedAt}
                      />
                      <Text type="danger">{testResults.search.error}</Text>
                    </>
                  )}
                </div>
              ) : null}
            </Card>

            <Card
              title="4. 最近一次 kb-gateway 请求示例（供调用方改造参考）"
              size="small"
              extra={
                curlInfo?.command ? (
                  <Button size="small" onClick={copyCurl}>
                    复制
                  </Button>
                ) : null
              }
            >
              <Text type="secondary">{curlInfo?.note || DEFAULT_CURL_NOTE}</Text>
              {curlInfo?.command ? (
                <div className="code-block-wrap">
                  <pre className="code-block">{curlInfo.command}</pre>
                </div>
              ) : null}
              {curlInfo?.headers && curlInfo.headers.length ? (
                <Table
                  rowKey="name"
                  size="small"
                  pagination={false}
                  columns={curlHeaderColumns}
                  dataSource={curlInfo.headers}
                  scroll={{ x: 'max-content' }}
                />
              ) : null}
            </Card>

            <Card
              title="5. 权限服务访问记录（最近 20 条）"
              size="small"
              extra={
                <Space wrap>
                  <Checkbox
                    checked={logOnlyUser}
                    onChange={(e) => {
                      const checked = e.target.checked;
                      setLogOnlyUser(checked);
                      const nextUnauth = checked ? false : logOnlyUnauth;
                      if (checked) setLogOnlyUnauth(false);
                      refreshAccessLog({ onlyUser: checked, onlyUnauth: nextUnauth });
                    }}
                  >
                    只看当前用户
                  </Checkbox>
                  <Checkbox
                    checked={logOnlyUnauth}
                    onChange={(e) => {
                      const checked = e.target.checked;
                      setLogOnlyUnauth(checked);
                      const nextUser = checked ? false : logOnlyUser;
                      if (checked) setLogOnlyUser(false);
                      refreshAccessLog({ onlyUser: nextUser, onlyUnauth: checked });
                    }}
                  >
                    只看 endpoint=unauthenticated
                  </Checkbox>
                  <Button size="small" loading={logLoading} onClick={() => refreshAccessLog()}>
                    刷新记录
                  </Button>
                </Space>
              }
            >
              <div style={{ marginBottom: 8 }}>
                <Text type="secondary">{logNoteText}</Text>
              </div>
              {logState.configured && !logState.error && !logState.note && logState.items.length ? (
                <Table
                  rowKey={(row, idx) => String(row.id ?? idx)}
                  size="small"
                  pagination={false}
                  loading={logLoading}
                  columns={accessLogColumns}
                  dataSource={logState.items}
                  scroll={{ x: 'max-content' }}
                />
              ) : null}
            </Card>
          </main>
        </div>
      </Content>
    </Layout>
  );
}
