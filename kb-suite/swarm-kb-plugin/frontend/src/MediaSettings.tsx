import { useEffect, useState, type ReactNode } from 'react';
import { loadBackends } from './backend';
import {
  MASK,
  MEDIA_KINDS,
  addressNote,
  defaultMedia,
  initialMedia,
  mediaBackendRow,
  mediaSaveBlock,
  testToast,
  type MediaBackend,
  type MediaKind,
  type MediaOverview,
  type MediaSetting,
  type MediaTest,
} from './media';
import { normalUrl, when } from './mineru';
import { rpc } from './rpc';
import { errorText, useToast } from './toast';
import { Button, Modal, Spinner, Switch } from './ui';

/**
 * One media parsing service (speech to text or video understanding): kept by kb-gateway and handed to every
 * knowledge backend that takes it. Opens on the saved setting; 测试 asks each backend whether it reaches the
 * address, from its own network.
 */
// Session cache per media kind so switching tabs renders immediately without a blocking spinner.
const cachedOverview: Partial<Record<MediaKind, MediaOverview>> = {};
const cachedStatuses: Partial<Record<MediaKind, MediaBackend[]>> = {};

export default function MediaSettings({ kind, onClose, head }: { kind: MediaKind; onClose: () => void; head?: ReactNode }) {
  const meta = MEDIA_KINDS[kind];
  const notify = useToast();
  const initial = cachedOverview[kind] ?? null;
  const [overview, setOverview] = useState<MediaOverview | null>(initial);
  const [form, setForm] = useState<MediaSetting>(() => (initial ? initialMedia(initial) : defaultMedia(kind)));
  const [statuses, setStatuses] = useState<MediaBackend[] | null>(() => cachedStatuses[kind] ?? null);
  const [loadingStatus, setLoadingStatus] = useState(() => !cachedStatuses[kind]);
  const [tested, setTested] = useState<MediaTest | null>(null);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    const fetchStatus = () => {
      setLoadingStatus(true);
      rpc
        .call<{ backends: MediaBackend[] }>('media.status', { kind })
        .then((data) => {
          cachedStatuses[kind] = data.backends;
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
      .call<MediaOverview>('media.get', { kind })
      .then((data) => {
        const had = Boolean(cachedOverview[kind]);
        cachedOverview[kind] = data;
        if (!alive) return;
        setOverview(data);
        if (!had) setForm(initialMedia(data));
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
  }, [kind]);

  const url = normalUrl(form.api_url);
  const blocked = mediaSaveBlock(form);
  const edit = (change: Partial<MediaSetting>) => {
    setForm((cur) => ({ ...cur, ...change }));
    if (change.api_url !== undefined || change.api_key !== undefined) setTested(null);
  };

  const test = async () => {
    setTesting(true);
    try {
      // one real call per backend, the way parsing will make it; a reasoning model may think for a while first
      const result = await rpc.call<MediaTest>('media.test', { kind, api_url: url, api_key: form.api_key, model: form.model }, 180000);
      setTested(result);
      const toast = testToast(result);
      notify(toast.text, !toast.ok);
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      setTesting(false);
    }
  };

  const save = async () => {
    setSaving(true);
    try {
      const data = await rpc.call<MediaOverview>('media.put', { kind, ...form, api_url: url });
      cachedOverview[kind] = data;
      cachedStatuses[kind] = data.backends;
      setOverview(data);
      setForm(data.saved ?? form);
      setStatuses(data.backends);
      setLoadingStatus(false);
      setTested(null);
      // the file types a backend takes follow this setting (audio and video once speech to text is on)
      await loadBackends(true);
      const failed = data.backends.filter((b) => b.supported && b.error);
      notify(failed.length ? `已保存，${failed.map((b) => b.label).join('、')} 没有采用：${failed[0].error}` : '已保存，对所有知识后端生效', failed.length > 0);
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      setSaving(false);
    }
  };

  const rows = statuses ?? overview?.backends ?? [];
  const pendingStatus = statuses === null && loadingStatus;
  const note = addressNote(form.api_url);
  return (
    <Modal
      title={meta.label}
      head={head}
      width={640}
      className="mineru-modal"
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>取消</Button>
          <Button variant="primary" title={blocked ?? undefined} disabled={!overview || saving || blocked !== null} onClick={() => void save()}>
            {saving ? '保存中…' : '保存'}
          </Button>
        </>
      }
    >
      {error ? <div className="field-hint field-error">{error}</div> : null}
      {!overview && !error ? <Spinner /> : null}
      {overview ? (
        <>
          <Switch checked={form.enabled} onChange={(enabled) => edit({ enabled })} label={meta.switchLabel} hint={meta.hint} />
          <section className="mineru-section">
            <label className="mineru-section-title" htmlFor={`media-url-${kind}`}>
              服务地址
            </label>
            <div className="mineru-url-row">
              <input
                id={`media-url-${kind}`}
                className="input mineru-url"
                value={form.api_url}
                placeholder={meta.defaultUrl}
                onChange={(e) => edit({ api_url: e.target.value })}
              />
              <Button disabled={testing} title="让每个知识后端从自己的网络，按解析时的方式实际调用一次（1 秒静音或一张小图）" onClick={() => void test()}>
                {testing ? '测试中…' : '测试'}
              </Button>
            </div>
            {note ? <div className="field-hint">{note}</div> : null}
          </section>
          <div className="media-fields">
            <section className="mineru-section">
              <label className="mineru-section-title" htmlFor={`media-model-${kind}`}>
                模型
              </label>
              <input
                id={`media-model-${kind}`}
                className="input mineru-url"
                value={form.model}
                placeholder={meta.modelPlaceholder}
                onChange={(e) => edit({ model: e.target.value })}
              />
            </section>
            <section className="mineru-section">
              <label className="mineru-section-title" htmlFor={`media-key-${kind}`}>
                密钥（可选）
              </label>
              <input
                id={`media-key-${kind}`}
                className="input mineru-url"
                type="password"
                autoComplete="new-password"
                value={form.api_key}
                placeholder={url ? '服务不需要密钥时留空' : '留空：用主模型服务的密钥'}
                title={form.api_key === MASK ? '已保存的密钥不显示；不改就保持不动，清空则删除' : undefined}
                onFocus={(e) => form.api_key === MASK && e.target.select()}
                onChange={(e) => edit({ api_key: e.target.value })}
              />
            </section>
          </div>

          <div className="mineru-backends" title={tested ? `上次测试 ${when(tested.tested_at)}` : undefined}>
            {rows.map((entry) => {
              const row = mediaBackendRow(entry, tested?.backends.find((b) => b.id === entry.id), pendingStatus);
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
