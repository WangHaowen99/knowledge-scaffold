import { CheckCircle2, CircleAlert, RefreshCw, TriangleAlert } from 'lucide-react';
import { useEffect, useState, type ReactElement } from 'react';
import {
  EMPTY,
  MODES,
  deploymentUrl,
  initialSetting,
  modeVerdict,
  normalUrl,
  saveBlock,
  statusLine,
  when,
  type AddressRecord,
  type BackendEntry,
  type Connectivity,
  type MineruMode,
  type MineruSetting,
  type ModeCheck,
  type ModeVerdict,
  type Overview,
  type Status,
} from './mineru';
import { rpc } from './rpc';
import { errorText, useToast } from './toast';
import { Badge, Button, Field, Modal, Spinner, Switch } from './ui';

function Results({ entries, pick }: { entries: BackendEntry[]; pick: (e: BackendEntry) => Status | undefined }) {
  return (
    <div className="mineru-results">
      {entries.map((entry) => {
        const line = statusLine(entry, pick(entry));
        return (
          <div key={entry.id} className="mineru-result">
            {line.ok ? <CheckCircle2 size={14} className="mineru-ok" /> : <CircleAlert size={14} className="mineru-bad" />}
            <span className="mineru-backend">{entry.label}</span>
            <span className={line.ok ? '' : 'muted'}>{line.text}</span>
            {entry.current ? <Badge>{entry.current.source === 'settings' ? '页面设置' : '部署配置'}</Badge> : null}
          </div>
        );
      })}
    </div>
  );
}

const VERDICT_ICONS: Record<ModeVerdict['tone'], ReactElement> = {
  ok: <CheckCircle2 size={14} className="mineru-ok" />,
  warn: <TriangleAlert size={14} className="mineru-warn" />,
  bad: <CircleAlert size={14} className="mineru-bad" />,
  pending: <Spinner size={14} />,
};

/**
 * The deployment's MinerU setting: kept by kb-gateway and handed to every knowledge backend.
 *
 * It opens on what kb-gateway keeps (the saved setting, the last connection test and mode checks of each
 * address) without asking MinerU anything; tests and checks run only when the user asks for them, and
 * their results are kept until run again. The backends' own states load beside it.
 */
export default function MineruSettings({ onClose }: { onClose: () => void }) {
  const notify = useToast();
  const [overview, setOverview] = useState<Overview | null>(null);
  const [form, setForm] = useState<MineruSetting>(EMPTY);
  const [records, setRecords] = useState<Record<string, AddressRecord>>({});
  const [running, setRunning] = useState<Record<string, boolean>>({});
  const [statuses, setStatuses] = useState<BackendEntry[] | null>(null);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const url = normalUrl(form.api_url);
  const record = records[url];
  const checkOf = (mode: MineruMode): ModeCheck | 'running' | undefined =>
    running[`${url}|${mode}`] ? 'running' : record?.modes?.[mode];
  const chosen = checkOf(form.mode);
  const blocked = saveBlock(form.enabled, chosen);

  const keep = (address: string, change: (r: AddressRecord) => AddressRecord) =>
    setRecords((cur) => ({ ...cur, [address]: change(cur[address] ?? {}) }));

  const check = async (mode: MineruMode, fresh: boolean) => {
    const address = url;
    if (!address || (!fresh && records[address]?.modes?.[mode])) return;
    const key = `${address}|${mode}`;
    setRunning((cur) => ({ ...cur, [key]: true }));
    try {
      const found = await rpc.call<ModeCheck>('mineru.check', { api_url: address, mode, fresh });
      keep(address, (r) => ({ ...r, modes: { ...r.modes, [mode]: found } }));
    } catch (err) {
      notify(`解析模式没有校验成功：${errorText(err)}`, true);
    } finally {
      setRunning((cur) => ({ ...cur, [key]: false }));
    }
  };

  useEffect(() => {
    rpc
      .call<Overview>('mineru.get')
      .then((data) => {
        setOverview(data);
        setForm(initialSetting(data));
        setRecords(data.checks ?? {});
      })
      .catch((err) => setError(errorText(err)));
    rpc
      .call<{ backends: BackendEntry[] }>('mineru.status')
      .then((data) => setStatuses(data.backends))
      .catch((err) => setStatuses([{ id: 'gateway', label: '知识网关', healthy: false, supported: false, error: errorText(err) }]));
  }, []);

  // before anything is saved, offer the address a backend runs with from its deployment (MinerU stays off)
  useEffect(() => {
    if (overview && !overview.saved && statuses && !form.api_url) {
      const offered = deploymentUrl(statuses);
      if (offered) setForm((cur) => (cur.api_url ? cur : { ...cur, api_url: offered }));
    }
  }, [overview, statuses]);

  const pick = (mode: MineruMode) => {
    setForm({ ...form, mode });
    if (form.enabled) void check(mode, false);
  };

  const test = async () => {
    const address = url;
    setTesting(true);
    if (form.enabled) void check(form.mode, true);
    try {
      const found = await rpc.call<Connectivity>('mineru.test', { api_url: address });
      keep(address, (r) => ({ ...r, connectivity: { tested_at: found.tested_at, backends: found.backends } }));
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      setTesting(false);
    }
  };

  const save = async () => {
    setSaving(true);
    try {
      const data = await rpc.call<Overview>('mineru.put', { ...form, api_url: url });
      setOverview({ ...data, checks: records });
      setForm(data.saved ?? form);
      setStatuses(data.backends);
      const failed = data.backends.filter((b) => b.supported && b.error);
      notify(failed.length ? `已保存，${failed.map((b) => b.label).join('、')} 没有采用：${failed[0].error}` : '已保存，对所有知识后端生效', failed.length > 0);
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      setSaving(false);
    }
  };

  const verdict = form.enabled ? modeVerdict(chosen) : null;
  const tested = record?.connectivity;
  return (
    <Modal
      title="MinerU 设置"
      width={560}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>关闭</Button>
          <Button
            variant="primary"
            title={blocked ?? undefined}
            disabled={!overview || saving || (form.enabled && !url) || blocked !== null}
            onClick={() => void save()}
          >
            {saving ? '保存中…' : chosen === 'running' && form.enabled ? '校验中…' : '保存配置'}
          </Button>
        </>
      }
    >
      {error ? <div className="field-hint field-error">{error}</div> : null}
      {!overview && !error ? <Spinner /> : null}
      {overview ? (
        <>
          <p className="muted mineru-intro">
            对所有知识后端生效：kb-service 用它识别图片和扫描件，WeKnora 和 DA 知识管线用它解析 PDF、Office 文件和图片。MinerU 需要单独部署（mineru-api 3.x，建议 3.4.5）。
          </p>
          <Switch
            checked={form.enabled}
            onChange={(enabled) => {
              setForm({ ...form, enabled });
              if (enabled) void check(form.mode, false);
            }}
            label="启用 MinerU"
            hint={overview.saved ? '关闭后各后端都不再把文档交给 MinerU' : '还没有保存过设置：打开并保存后各后端才使用这里的 MinerU'}
          />
          <Field label="访问地址" hint="同一台机器上的 MinerU 填 http://host.docker.internal:端口；不要填 127.0.0.1 或 localhost">
            <div className="row-inline">
              <input
                className="input mineru-url"
                value={form.api_url}
                placeholder="http://mineru.example.com:8000"
                onChange={(e) => setForm({ ...form, api_url: e.target.value })}
              />
              <Button icon={<RefreshCw size={13} />} disabled={!url || testing} onClick={() => void test()}>
                {testing ? '测试中…' : '测试连通性'}
              </Button>
            </div>
          </Field>
          {tested ? (
            <>
              <span className="field-hint mineru-when">上次测试：{when(tested.tested_at)}</span>
              <Results entries={tested.backends} pick={(e) => e.status} />
            </>
          ) : null}
          <div className="field">
            <span className="field-label">解析模式</span>
            <div className="mineru-modes" role="radiogroup" aria-label="解析模式">
              {MODES.map((mode) => {
                const found = modeVerdict(checkOf(mode.key));
                return (
                  <button
                    key={mode.key}
                    type="button"
                    role="radio"
                    aria-checked={form.mode === mode.key}
                    className={`mineru-mode ${form.mode === mode.key ? 'mineru-mode-active' : ''}`}
                    onClick={() => pick(mode.key)}
                  >
                    <span className="mineru-mode-name">
                      {mode.label}
                      {found ? <span className={`mineru-verdict mineru-verdict-${found.tone}`}>{found.badge}</span> : null}
                    </span>
                    <span className="mineru-mode-hint">{mode.hint}</span>
                  </button>
                );
              })}
            </div>
            {verdict ? (
              <div className="mineru-check">
                {VERDICT_ICONS[verdict.tone]}
                <span>
                  {verdict.text}
                  {chosen && chosen !== 'running' && chosen.checked_at ? `（${when(chosen.checked_at)} 校验）` : ''}
                </span>
                {chosen !== 'running' ? (
                  <button type="button" className="link-btn" onClick={() => void check(form.mode, true)}>
                    重新校验
                  </button>
                ) : null}
              </div>
            ) : null}
            {form.enabled && !chosen && url ? (
              <button type="button" className="link-btn mineru-check" onClick={() => void check(form.mode, true)}>
                校验这个模式能不能用
              </button>
            ) : null}
          </div>
          <div className="field">
            <span className="field-label">各知识后端现在的状态</span>
            {statuses === null ? (
              <span className="field-hint">
                <Spinner size={12} /> 正在读取各后端的状态…
              </span>
            ) : (
              <Results entries={statuses} pick={(e) => e.current?.status} />
            )}
            {!overview.saved ? <span className="field-hint">还没有在页面上保存过，各后端用部署时的配置</span> : null}
          </div>
        </>
      ) : null}
    </Modal>
  );
}
