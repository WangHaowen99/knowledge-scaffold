import { useEffect, useId, useState } from 'react';
import { errorText } from '../../api/errors.js';

const STATUS = { notified: '已通知', unnotified: '未通知', stopped: '已停止推荐' };

export default function InheritanceFields({ api, options, value, onChange }) {
  const uid = useId();
  const [sources, setSources] = useState([]);
  const [versions, setVersions] = useState([]);
  const [sourcesStatus, setSourcesStatus] = useState('idle');
  const [versionsStatus, setVersionsStatus] = useState('idle');
  const [sourcesError, setSourcesError] = useState('');
  const [versionsError, setVersionsError] = useState('');
  const [sourcesRetry, setSourcesRetry] = useState(0);
  const [versionsRetry, setVersionsRetry] = useState(0);
  const selected = options.find((item) => item.pack === value?.pack && item.id === value?.option) || options[0];
  useEffect(() => {
    if (!value || !options.length) { setSourcesStatus('idle'); return undefined; }
    const controller = new AbortController();
    setSourcesStatus('loading');
    setSourcesError('');
    api.dependencySources({ signal: controller.signal }).then((r) => {
      if (controller.signal.aborted) return;
      setSources(r.items || []);
      setSourcesStatus('loaded');
    }).catch((e) => {
      if (controller.signal.aborted) return;
      setSourcesError(errorText(e));
      setSourcesStatus('error');
    });
    return () => controller.abort();
  }, [api, !!value, options.length, sourcesRetry]);
  useEffect(() => {
    const controller = new AbortController();
    setVersions([]);
    if (!value?.source_project_id) { setVersionsStatus('idle'); return undefined; }
    setVersionsStatus('loading');
    setVersionsError('');
    api.dependencySourceVersions(value.source_project_id, { signal: controller.signal }).then((r) => {
      if (controller.signal.aborted) return;
      setVersions(r.items || []);
      setVersionsStatus('loaded');
    }).catch((e) => {
      if (controller.signal.aborted) return;
      setVersionsError(errorText(e));
      setVersionsStatus('error');
    });
    return () => controller.abort();
  }, [api, value?.source_project_id, versionsRetry]);
  if (!options.length) return null;
  const change = (patch) => onChange({ pack: selected.pack, option: selected.id, mode: 'extend_only', ...value, ...patch });
  return (
    <fieldset className="mt16" style={{ border: '1px solid var(--line)', borderRadius: 8, padding: 16 }}>
      <legend>继承公共本体</legend>
      <label htmlFor={uid + '-enabled'} className="row g8">
        <input id={uid + '-enabled'} name="inherit" type="checkbox" checked={!!value} onChange={(e) => onChange(e.target.checked ? { pack: selected.pack, option: selected.id, mode: 'extend_only' } : null)} />
        新项目在公共本体基础上构建
      </label>
      {value ? (
        <div className="col g12 mt12">
          <label htmlFor={uid + '-source'}>公共来源项目</label>
          <select id={uid + '-source'} name="inherit_source" className="inp" value={value.source_project_id || ''} onChange={(e) => change({ source_project_id: e.target.value, release_id: '', source: null })}>
            <option value="">请选择来源项目</option>
            {sources.map((item) => <option key={item.project_id} value={item.project_id}>{item.name}</option>)}
          </select>
          {sourcesStatus === 'loading' ? <p className="xs muted" role="status" aria-live="polite">正在加载公共来源项目…</p> : null}
          {sourcesStatus === 'loaded' && sources.length === 0 ? <p className="xs muted">暂无可继承的公共来源项目</p> : null}
          {sourcesStatus === 'error' ? <p className="xs" role="alert">来源项目加载失败：{sourcesError} <button type="button" className="link xs" onClick={() => setSourcesRetry((n) => n + 1)}>重试</button></p> : null}
          <label htmlFor={uid + '-version'}>公共版本</label>
          <select id={uid + '-version'} name="inherit_version" className="inp" value={value.release_id || ''} onChange={(e) => {
            const row = versions.find((item) => item.release_id === e.target.value);
            const source = sources.find((item) => item.project_id === value.source_project_id);
            change({ release_id: row?.release_id || '', source: row ? {
              pack: selected.pack, source_project_id: source.project_id, ontology_id: source.ontology_id,
              release_id: row.release_id, version: row.version, digest: row.package_digest,
            } : null });
          }}>
            <option value="">请选择已通知版本</option>
            {versions.map((item) => <option key={item.release_id} value={item.release_id} disabled={!item.selectable}>{item.version} · {STATUS[item.recommendation] || item.recommendation}</option>)}
          </select>
          {versionsStatus === 'loading' ? <p className="xs muted" role="status" aria-live="polite">正在加载公共版本…</p> : null}
          {versionsStatus === 'loaded' && !versions.some((item) => item.selectable) ? <p className="xs muted">暂无可选择的已通知版本</p> : null}
          {versionsStatus === 'error' ? <p className="xs" role="alert">公共版本加载失败：{versionsError} <button type="button" className="link xs" onClick={() => setVersionsRetry((n) => n + 1)}>重试</button></p> : null}
          <fieldset style={{ border: 0, padding: 0 }}>
            <legend>继承模式</legend>
            {[['extend_only', '继承扩展：保留公共定义，增加场景内容'], ['customizable', '继承定制：允许本地修改公共定义，保留继承成员']].map(([mode, label]) => (
              <label key={mode} htmlFor={uid + '-' + mode} className="row g8 mt8">
                <input id={uid + '-' + mode} type="radio" name="inherit_mode" value={mode} checked={value.mode === mode} onChange={() => change({ mode })} />{label}
              </label>
            ))}
          </fieldset>
          <p className="xs muted">创建后来源固定；后续公共版本由本项目主动选择更新。</p>
        </div>
      ) : null}
    </fieldset>
  );
}
