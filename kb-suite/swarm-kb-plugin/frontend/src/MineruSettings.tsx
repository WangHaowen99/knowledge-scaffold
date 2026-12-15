import { useEffect, useState, type ReactNode } from 'react';
import { loadBackends } from './backend';
import {
  DEFAULT_URL,
  EMPTY,
  MODES,
  backendRow,
  cardVerdict,
  connectivityToast,
  deploymentUrl,
  initialSetting,
  modeVerdict,
  normalUrl,
  saveBlock,
  unreachableModes,
  when,
  type AddressRecord,
  type BackendEntry,
  type Connectivity,
  type MineruMode,
  type MineruSetting,
  type ModeCheck,
  type Overview,
} from './mineru';
import { rpc } from './rpc';
import { errorText, useToast } from './toast';
import { Button, Modal, Spinner, Switch } from './ui';

const ADDRESS_HINT = '同一台机器上的 MinerU 填 http://host.docker.internal:端口，不要填 127.0.0.1 或 localhost';

/**
 * The deployment's MinerU setting: kept by kb-gateway and handed to every knowledge backend.
 *
 * It opens on what kb-gateway keeps (the saved setting, the last connection test and mode checks of each
 * address) without asking MinerU anything; 测试 checks the connection and the chosen mode, picking a mode
 * checks it once, and results are kept until run again. The backends' own states load beside it.
 */
// Session cache so switching between MinerU / 语音转写 / 视频理解 renders immediately without blocking.
let cachedOverview: Overview | null = null;
let cachedStatuses: BackendEntry[] | null = null;

export default function MineruSettings({ onClose, head }: { onClose: () => void; head?: ReactNode }) {
  const notify = useToast();
  const [overview, setOverview] = useState<Overview | null>(cachedOverview);
  const [form, setForm] = useState<MineruSetting>(() => (cachedOverview ? initialSetting(cachedOverview) : EMPTY));
  const [records, setRecords] = useState<Record<string, AddressRecord>>(() => cachedOverview?.checks ?? {});
  const [running, setRunning] = useState<Record<string, boolean>>({});
  const [statuses, setStatuses] = useState<BackendEntry[] | null>(cachedStatuses);
  const [loadingStatus, setLoadingStatus] = useState(cachedStatuses === null);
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
    setRecords((cur) => {
      const next = { ...cur, [address]: change(cur[address] ?? {}) };
      if (cachedOverview) cachedOverview = { ...cachedOverview, checks: next };
      return next;
    });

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
    let alive = true;
    const fetchStatus = () => {
      setLoadingStatus(true);
      rpc
        .call<{ backends: BackendEntry[] }>('mineru.status')
        .then((data) => {
          cachedStatuses = data.backends;
          if (!alive) return;
          setStatuses(data.backends);
          setLoadingStatus(false);
        })
        .catch((err) => {
          if (!alive) return;
          setStatuses([{ id: 'gateway', label: '知识网关', healthy: false, supported: false, error: errorText(err) }]);
          setLoadingStatus(false);
        });
    };
    // Load the saved setting first (local read, instant) so status probing never blocks showing the form.
    rpc
      .call<Overview>('mineru.get')
      .then((data) => {
        cachedOverview = data;
        if (!alive) return;
        setOverview(data);
        setForm((cur) => (cachedOverview === data && overview ? cur : initialSetting(data)));
        setRecords(data.checks ?? {});
        fetchStatus();
      })
      .catch((err) => {
        if (!alive) return;
        setError(errorText(err));
        setLoadingStatus(false);
      });
    return () => {
      alive = false;
    };
  }, []);

  // before anything is saved, offer the address a backend runs with from its deployment (MinerU stays off)
  useEffect(() => {
    if (overview && !overview.saved && statuses && (!form.api_url || form.api_url === DEFAULT_URL)) {
      const offered = deploymentUrl(statuses);
      if (offered) setForm((cur) => (cur.api_url && cur.api_url !== DEFAULT_URL ? cur : { ...cur, api_url: offered }));
    }
  }, [overview, statuses]);

  const pick = (mode: MineruMode) => {
    setForm({ ...form, mode });
    if (form.enabled) void check(mode, false);
  };

  // 测试: whether every backend reaches the address; only run the mode trial when reachable, otherwise mark all modes unavailable
  const test = async () => {
    const address = url;
    setTesting(true);
    try {
      const found = await rpc.call<Connectivity>('mineru.test', { api_url: address });
      const failedModes = unreachableModes(found.backends, found.tested_at);
      keep(address, (r) => ({
        ...r,
        connectivity: { tested_at: found.tested_at, backends: found.backends },
        ...(failedModes ? { modes: { ...r.modes, ...failedModes } } : {}),
      }));
      const toast = connectivityToast(found.backends);
      notify(toast.text, !toast.ok);
      if (!failedModes) void check(form.mode, true);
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
      cachedOverview = { ...data, checks: records };
      cachedStatuses = data.backends;
      setOverview(cachedOverview);
      setForm(data.saved ?? form);
      setStatuses(data.backends);
      setLoadingStatus(false);
      // the file types a backend takes follow this setting (PDF, Office and images once MinerU is on)
      await loadBackends(true);
      const failed = data.backends.filter((b) => b.supported && b.error);
      notify(failed.length ? `已保存，${failed.map((b) => b.label).join('、')} 没有采用：${failed[0].error}` : '已保存，对所有知识后端生效', failed.length > 0);
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      setSaving(false);
    }
  };

  const tested = record?.connectivity;
  const rows = statuses ?? overview?.backends ?? tested?.backends ?? [];
  const pendingStatus = statuses === null && loadingStatus;
  const testRunning = testing || chosen === 'running';
  return (
    <Modal
      title="MinerU 解析"
      head={head}
      width={640}
      className="mineru-modal"
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>取消</Button>
          <Button
            variant="primary"
            title={blocked ?? undefined}
            disabled={!overview || saving || (form.enabled && !url) || blocked !== null}
            onClick={() => void save()}
          >
            {saving ? '保存中…' : chosen === 'running' && form.enabled ? '校验中…' : '保存'}
          </Button>
        </>
      }
    >
      {error ? <div className="field-hint field-error">{error}</div> : null}
      {!overview && !error ? <Spinner /> : null}
      {overview ? (
        <>
          <Switch
            checked={form.enabled}
            onChange={(enabled) => {
              setForm({ ...form, enabled });
              if (enabled) void check(form.mode, false);
            }}
            label="用 MinerU 解析 PDF 和图片"
          />
          <section className="mineru-section">
            <label className="mineru-section-title" htmlFor="mineru-url">
              服务地址
            </label>
            <div className="mineru-url-row">
              <input
                id="mineru-url"
                className="input mineru-url"
                value={form.api_url}
                placeholder={DEFAULT_URL}
                title={ADDRESS_HINT}
                onChange={(e) => setForm({ ...form, api_url: e.target.value })}
              />
              <Button disabled={!url || testRunning} title="测试连通性和所选的解析模式" onClick={() => void test()}>
                {testRunning ? '测试中…' : '测试'}
              </Button>
            </div>
          </section>

          <div className="mineru-modes" role="radiogroup" aria-label="解析模式">
            {MODES.map((mode) => {
              const active = form.mode === mode.key;
              const found = checkOf(mode.key);
              const verdict = cardVerdict(found);
              const detail = modeVerdict(found);
              const at = found && found !== 'running' && found.checked_at ? `（${when(found.checked_at)} 校验）` : '';
              return (
                <button
                  key={mode.key}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  className={`mineru-mode ${active ? 'mineru-mode-active' : ''}`}
                  onClick={() => pick(mode.key)}
                >
                  <span className="mineru-mode-name">{mode.label}</span>
                  <span className="mineru-mode-hint">{mode.hint}</span>
                  {verdict ? (
                    <span className={`mineru-verdict mineru-verdict-${verdict.tone}`} title={detail ? `${detail.text}${at}` : undefined}>
                      {verdict.tone === 'pending' ? <Spinner size={10} /> : null}
                      {verdict.text}
                    </span>
                  ) : null}
                </button>
              );
            })}
          </div>

          <div className="mineru-backends" title={tested ? `上次测试 ${when(tested.tested_at)}` : undefined}>
            {rows.map((entry) => {
              const row = backendRow(entry, tested?.backends.find((b) => b.id === entry.id), url, pendingStatus);
              return (
                <div key={entry.id} className="mineru-backend-row" title={row.detail || undefined}>
                  <i className={`mineru-dot mineru-dot-${row.tone}`} />
                  <span className="mineru-backend-name">{entry.label}</span>
                  <span className={`mineru-backend-tag mineru-backend-tag-${row.tone}`} title={row.text}>
                    {pendingStatus && !tested && entry.supported && entry.healthy ? <Spinner size={11} /> : null}
                    <span className="mineru-backend-tag-text">{row.text}</span>
                  </span>
                </div>
              );
            })}
          </div>
        </>
      ) : null}
    </Modal>
  );
}
