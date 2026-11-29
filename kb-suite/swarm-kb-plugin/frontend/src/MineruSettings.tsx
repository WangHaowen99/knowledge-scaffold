import { CheckCircle2, CircleAlert, RefreshCw, TriangleAlert } from 'lucide-react';
import { useEffect, useState, type ReactElement } from 'react';
import {
  EMPTY,
  MODES,
  checkKey,
  initialSetting,
  modeVerdict,
  saveBlock,
  statusLine,
  type BackendEntry,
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

/** The deployment's MinerU setting: kept by kb-gateway and handed to every knowledge backend. */
export default function MineruSettings({ onClose }: { onClose: () => void }) {
  const notify = useToast();
  const [overview, setOverview] = useState<Overview | null>(null);
  const [form, setForm] = useState<MineruSetting>(EMPTY);
  const [tested, setTested] = useState<BackendEntry[] | null>(null);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // mode checks by address and mode: a synthetic page parsed with the mode (kb-gateway keeps results 10 minutes)
  const [checks, setChecks] = useState<Record<string, ModeCheck | 'running'>>({});

  const check = async (url: string, mode: MineruMode, fresh = false) => {
    const key = checkKey(url, mode);
    if (!url.trim() || (!fresh && checks[key] !== undefined)) return;
    setChecks((cur) => ({ ...cur, [key]: 'running' }));
    try {
      const found = await rpc.call<ModeCheck>('mineru.check', { api_url: url.trim(), mode, fresh });
      setChecks((cur) => ({ ...cur, [key]: found }));
    } catch (err) {
      setChecks((cur) => ({ ...cur, [key]: { mode, supported: null, slow: false, seconds: null, message: `没有校验成功：${errorText(err)}` } }));
    }
  };

  const load = async () => {
    try {
      const data = await rpc.call<Overview>('mineru.get');
      const start = initialSetting(data);
      setOverview(data);
      setForm(start);
      if (start.enabled) void check(start.api_url, start.mode);
    } catch (err) {
      setError(errorText(err));
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const urlMissing = !form.api_url.trim();
  const chosen = checks[checkKey(form.api_url, form.mode)];
  const blocked = saveBlock(form.enabled, chosen);
  const pick = (mode: MineruMode) => {
    setForm({ ...form, mode });
    if (form.enabled) void check(form.api_url, mode);
  };
  const test = async () => {
    setTesting(true);
    if (form.enabled) void check(form.api_url, form.mode);
    try {
      setTested((await rpc.call<{ backends: BackendEntry[] }>('mineru.test', { api_url: form.api_url.trim() })).backends);
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      setTesting(false);
    }
  };

  const save = async () => {
    setSaving(true);
    try {
      const data = await rpc.call<Overview>('mineru.put', { ...form, api_url: form.api_url.trim() });
      setOverview(data);
      setTested(null);
      const failed = data.backends.filter((b) => b.supported && b.error);
      notify(failed.length ? `已保存，${failed.map((b) => b.label).join('、')} 没有采用：${failed[0].error}` : '已保存，对所有知识后端生效', failed.length > 0);
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      setSaving(false);
    }
  };

  const supported = overview?.backends.filter((b) => b.supported) ?? [];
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
            disabled={!overview || saving || (form.enabled && urlMissing) || blocked !== null}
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
              if (enabled) void check(form.api_url, form.mode);
            }}
            label="启用 MinerU"
            hint="关闭后各后端都不再把文档交给 MinerU"
          />
          <Field label="访问地址" hint="同一台机器上的 MinerU 填 http://host.docker.internal:端口；不要填 127.0.0.1 或 localhost">
            <div className="row-inline">
              <input
                className="input mineru-url"
                value={form.api_url}
                placeholder="http://mineru.example.com:8000"
                onChange={(e) => setForm({ ...form, api_url: e.target.value })}
              />
              <Button icon={<RefreshCw size={13} />} disabled={urlMissing || testing} onClick={() => void test()}>
                {testing ? '测试中…' : '测试连通性'}
              </Button>
            </div>
          </Field>
          {tested ? <Results entries={tested} pick={(e) => e.status} /> : null}
          <div className="field">
            <span className="field-label">解析模式</span>
            <div className="mineru-modes" role="radiogroup" aria-label="解析模式">
              {MODES.map((mode) => {
                const verdict = form.enabled ? modeVerdict(checks[checkKey(form.api_url, mode.key)]) : null;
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
                      {verdict ? <span className={`mineru-verdict mineru-verdict-${verdict.tone}`}>{verdict.badge}</span> : null}
                    </span>
                    <span className="mineru-mode-hint">{mode.hint}</span>
                  </button>
                );
              })}
            </div>
            {form.enabled && modeVerdict(chosen) ? (
              <div className="mineru-check">
                {VERDICT_ICONS[modeVerdict(chosen)!.tone]}
                <span>{modeVerdict(chosen)!.text}</span>
                {chosen !== 'running' ? (
                  <button type="button" className="link-btn" onClick={() => void check(form.api_url, form.mode, true)}>
                    重新校验
                  </button>
                ) : null}
              </div>
            ) : null}
          </div>
          <div className="field">
            <span className="field-label">各知识后端现在的状态</span>
            {supported.length ? (
              <Results entries={overview.backends} pick={(e) => e.current?.status} />
            ) : (
              <span className="field-hint">没有知识后端使用 MinerU 设置</span>
            )}
            {!overview.saved ? <span className="field-hint">还没有在页面上保存过，各后端用部署时的配置</span> : null}
          </div>
        </>
      ) : null}
    </Modal>
  );
}
