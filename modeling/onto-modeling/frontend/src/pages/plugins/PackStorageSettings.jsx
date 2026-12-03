import { useEffect, useId, useState } from 'react';
import { useApp } from '../../app/context.js';
import { errorText } from '../../api/errors.js';
import { Button, Note } from '../../ui/index.jsx';

function StorageRow({ item, readonly, busy, onSave }) {
  const [selected, setSelected] = useState(item.storage);
  const id = useId();
  useEffect(() => setSelected(item.storage), [item.storage]);
  return (
    <form aria-labelledby={`${id}-title`} onSubmit={(event) => { event.preventDefault(); onSave(item, selected); }}>
      <fieldset disabled={readonly || busy} style={{ border: 0, margin: '12px 0', padding: 0 }}>
        <legend id={`${id}-title`} className="b sm">{item.key}</legend>
        <div className="row wrap g16 mt8">
          <label className="row g4"><input type="radio" name={`${id}-storage`} value="independent"
            checked={selected === 'independent'} onChange={() => setSelected('independent')} />独立保存</label>
          <label className="row g4"><input type="radio" name={`${id}-storage`} value="versioned"
            checked={selected === 'versioned'} onChange={() => setSelected('versioned')} />纳入项目版本</label>
          <Button type="submit" size="sm" kind="soft" disabled={selected === item.storage || busy}>保存存放方式</Button>
        </div>
        <p className="xs muted" id={`${id}-help`}>
          {selected === 'independent'
            ? '独立保存，不产生项目版本，不随版本回退、项目备份、克隆和迁移。'
            : '保存产生项目版本，数据随项目版本回退、备份、克隆和迁移。'}
        </p>
        {selected !== item.storage && item.has_data ? (
          <p className="xs" style={{ color: 'var(--amber)' }}>保存后会将现有数据迁到所选位置；纳入或移出版本会产生一次项目版本。</p>
        ) : null}
      </fieldset>
    </form>
  );
}

export default function PackStorageSettings({ projectId, pack, enabled }) {
  const { api } = useApp();
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let live = true;
    setData(null); setError(null); setNotice('');
    if (projectId && enabled) api.packStorage(projectId, pack).then((result) => {
      if (live) setData(result);
    }).catch((failure) => { if (live) setError(errorText(failure)); });
    return () => { live = false; };
  }, [api, projectId, pack, enabled]);
  if (!projectId || !enabled || (!error && (!data || !data.items.length))) return null;
  const save = async (item, storage) => {
    if (busy) return;
    setBusy(true); setNotice(''); setError(null);
    try {
      const result = await api.savePackStorage(projectId, pack, item.key,
        { storage, expected_storage: item.storage, revision: item.revision });
      setData(result); setNotice('数据存放方式已保存，现有数据已保留。');
    } catch (failure) {
      setError(errorText(failure));
      try { setData(await api.packStorage(projectId, pack)); } catch { /* 保留当前设置，明确显示错误。 */ }
    } finally { setBusy(false); }
  };
  return (
    <section className="card mt16" aria-label="本项目的插件数据存放方式">
      <div className="card-h"><h3>本项目的数据存放方式</h3></div>
      <div className="card-b">
        <p className="sm muted">设置仅影响当前项目，直接使用已安装插件的数据声明，无需修改或重新导入插件包。</p>
        {error ? <Note tone="red"><span role="alert">{error}</span></Note> : null}
        {notice ? <p role="status" className="sm">{notice}</p> : null}
        {data?.readonly ? <Note tone="gray">项目已归档，只能查看。</Note> : null}
        {data?.items.map((item) => <StorageRow key={item.key} item={item} readonly={data.readonly} busy={busy} onSave={save} />)}
      </div>
    </section>
  );
}
