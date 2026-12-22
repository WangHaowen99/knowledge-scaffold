import { useEffect, useRef, useState } from 'react';
import { allPages, api, requestId } from './api.js';
import { Alert, Button, Empty, Field, Heading, Modal } from './ui.jsx';
import { draftProgress, graphScopeProblem, mappingReleaseRow, unchangedCopy } from './domain.js';
import { DraftProgress, MappingEditor } from './MappingEditor.jsx';
import { SourceEditor } from './SourceEditor.jsx';
import { ScopeSummary } from './SourceScope.jsx';

function CatalogSkeleton() {
  return <div className="catalog-skeleton" role="status" aria-label="正在加载 Mapping 列表">
    <div className="catalog-controls"><i /><i /><i /><i /></div>
    <div className="panel">{Array.from({ length: 5 }, (_, index) =>
      <div key={index}><i /><i /><i /><i /><i /></div>)}</div>
  </div>;
}

function RemoveMapping({ family, onClose, onDeleted }) {
  const [impact, setImpact] = useState(null), [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0), [busy, setBusy] = useState(false);
  const path = `/mapping-families/${family.id}`;
  useEffect(() => {
    let live = true;
    setImpact(null); setError('');
    api(`${path}/removal`).then((data) => { if (live) setImpact(data); })
      .catch((reason) => { if (live) setError(reason.message); });
    return () => { live = false; };
  }, [path, attempt]);
  async function confirm() {
    setBusy(true);
    try {
      await api(`${path}?fingerprint=${encodeURIComponent(impact.fingerprint)}`, undefined, 'DELETE');
      onDeleted();
    } catch (reason) {
      if (reason.code === 'family_in_use' && reason.details) setImpact(reason.details);
      else { setImpact(null); setError(reason.message); }
    } finally { setBusy(false); }
  }
  const used = impact?.workspaces.length > 0;
  return <Modal title={used ? '此 Mapping 正在使用' : '删除 Mapping？'} onClose={() => !busy && onClose()} footer={<>
    <Button disabled={busy} onClick={onClose}>{used || error ? '关闭' : '取消'}</Button>
    {used || error ? <Button onClick={() => setAttempt(attempt + 1)}>重新检查</Button>
      : <Button variant="danger-fill" disabled={!impact} busy={busy} onClick={confirm}>确认删除</Button>}
  </>}>
    <div className="mapping-removal">
      <strong>{impact?.name || family.name}</strong>
      {error ? <Alert tone="red">{error}</Alert> : !impact ? <p role="status">正在检查版本和工作空间…</p> : used ? <>
        <p>请先在以下工作空间的「Mapping 管理」中取消选用或改选其他 Mapping。</p>
        <ul>{impact.workspaces.map((item, index) => <li key={index}><span>{item.name || '无查看权限的工作空间'}</span><b>{item.version}</b></li>)}</ul>
      </> : <>
        <p>{impact.versions ? `共 ${impact.versions} 个版本，${impact.active ? `将自动撤回其中 ${impact.active} 个已发布版本` : '均已撤回'}。` : '尚未发布。'}
          {impact.drafts > 0 && `将同时删除 ${impact.drafts} 份草稿。`}</p>
        <p>删除后名称可重新使用，操作不可撤销。知识包、数据源和历史评测记录不受影响。</p>
      </>}
    </div>
  </Modal>;
}

export function MappingLibrary({ navigate, refreshSources, registerDirty }) {
  const [creatingSource, setCreatingSource] = useState(false);
  const [draftChoice, setDraftChoice] = useState(null);
  const [more, setMore] = useState(null);
  const [removing, setRemoving] = useState(null);
  const [discard, setDiscard] = useState(null);
  const [release, setRelease] = useState('');
  const [metadata, setMetadata] = useState(null);
  async function saveDetails() {
    setBusy(true); setError('');
    try {
      await api(`/mapping-families/${metadata.id}`, { name: metadata.name.trim(), description: metadata.description.trim(),
        revision: metadata.revision }, 'PATCH');
      setMetadata(null); refresh();
    } catch (reason) { setError(reason.message); } finally { setBusy(false); }
  }
  const [catalog, setCatalog] = useState(null), [reload, setReload] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState(''), [editor, setEditor] = useState(null);
  const [form, setForm] = useState(null), [busy, setBusy] = useState(false);
  const [query, setQuery] = useState(''), [pack, setPack] = useState(''), [source, setSource] = useState('');
  const [page, setPage] = useState(0), [ascending, setAscending] = useState(true);
  const refresh = () => setReload((previous) => previous + 1);
  useEffect(() => {
    let live = true;
    setError(''); setLoadError(''); setLoading(true);
    Promise.all([allPages('/packages'), allPages('/mapping-families'), allPages('/mapping-drafts'), allPages('/data-sources')])
      .then(async ([packages, families, drafts, sources]) => {
        if (!live) return;
        const records = await Promise.all(packages.map(async (item) => {
          const id = encodeURIComponent(item.ontology_id);
          const [releases, versions] = await Promise.allSettled([allPages(`/packages/${id}/releases`), allPages(`/mappings?ontology_id=${id}`)]);
          return { ...item, releases: releases.value?.filter((row) => row.kind === 'release') || [],
            versions: versions.value || [], failed: !!(releases.reason || versions.reason) };
        }));
        if (!live) return;
        if (records.some((item) => item.failed) && catalog) {
          setLoadError('部分知识包同步失败，仍显示上次加载的列表。');
          return;
        }
        setCatalog({ packages: records, families, drafts, sources });
        setPack((value) => records.some((item) => item.ontology_id === value) ? value : '');
        setRelease((value) => records.some((item) => item.releases.some((row) => row.release_id === value)) ? value : '');
        setSource((value) => sources.some((item) => item.id === value) ? value : '');
      }).catch((reason) => { if (live) setLoadError(reason.message || '目录加载失败'); })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [reload]);
  const { packages = [], families = [], drafts = [], sources = [] } = catalog || {};
  useEffect(() => {
    if (loading || editor || !drafts.some((item) => draftProgress(item.checks?.trial).polling)) return;
    let live = true;
    const timer = setTimeout(async () => {
      try {
        const updated = await allPages('/mapping-drafts');
        if (live) setCatalog((previous) => ({ ...previous, drafts: updated }));
      } catch {
        if (live) setLoadError('试查状态更新失败，请重新加载。');
      }
    }, 2000);
    return () => { live = false; clearTimeout(timer); };
  }, [drafts, loading, editor]);
  const packageOf = (id) => packages.find((item) => item.ontology_id === id);
  const sourceOf = (id) => sources.find((item) => item.id === id);
  const start = (family = null, parent = null, immediate = false) => {
    setError('');
    const selected = sourceOf(source);
    const ontology = family?.ontology_id || pack;
    const preferred = parent?.base_release_id || (family ? family.package_ref.release_id : release);
    const reference = family ? sourceOf(family.data_source_id) : selected;
    const options = { ontology, release: packageOf(ontology)?.releases.some((row) => row.release_id === preferred) ? preferred : '',
      source: reference && eligible(reference) ? reference.id : '',
      name: family?.name || '', description: family?.description || '', family, parent, manual: '' };
    if (immediate && options.source && options.release && reference.provider !== 'nl2sql_template' && !graphScopeProblem(reference)) generate(options, true);
    else setForm(options);
  };
  function edit(family, pending, parent, immediate = true) {
    if (pending.length > 1) setDraftChoice({ family, pending });
    else if (pending.length) open(family, pending[0]);
    else start(family, parent, immediate);
  }
  const change = (values) => { setError(''); setForm({ ...form, ...values }); };
  async function open(family, draft, versions = false) {
    const selected = sourceOf(draft?.data_source_id || family.data_source_id);
    if (!versions && (!selected || selected.revision !== draft.data_source_revision)) {
      setDiscard({ family, draft }); return;
    }
    setBusy(true); setError('');
    try {
      const initial = draft ? await api(`/mapping-drafts/${draft.id}`) : null;
      setEditor({ family, source: selected || { name: '已删除' }, initial, versions });
    } catch (reason) { setError(reason.message); } finally { setBusy(false); }
  }
  async function generate(form, automatic = false) {
    const selected = sourceOf(form.source);
    if (!selected || !form.name.trim() || !form.release) return;
    const input = { family_id: form.family?.id, parent_mapping_id: form.parent?.mapping_id,
      family_name: form.name.trim(), description: form.description.trim(),
      package_ref: { ontology_id: form.ontology, release_id: form.release },
      schema_source: { kind: selected.mode === 'dataset' ? 'upload' : selected.mode,
        data_source_id: selected.id, workspace_ref: selected.workspace_ref } };
    if (selected.provider === 'nl2sql_template' && form.manual.trim()) {
      try { input.schema_source.tables = JSON.parse(form.manual); }
      catch { setError('表结构格式不正确，请按示例填写 JSON。'); return; }
    }
    const intent = requestId('new-mapping', JSON.stringify(input));
    setBusy(true); setError('');
    try {
      const initial = await api('/mapping-drafts', { ...input, request_id: intent.id });
      intent.done(); setForm(null);
      setEditor({ source: selected, initial, temporary: automatic && unchangedCopy(initial, form.parent, selected),
        family: { id: initial.family_id, name: initial.family_name, ontology_id: form.ontology,
        package_ref: initial.package_ref, data_source_id: selected.id, description: form.description } });
    } catch (reason) { setForm(form); setError(reason.message); } finally { setBusy(false); }
  }
  const rows = families.filter((family) => (!pack || family.ontology_id === pack) && (!source || family.data_source_id === source) &&
    [family.name, family.description, sourceOf(family.data_source_id)?.name].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
    .map((family) => mappingReleaseRow(family, packageOf(family.ontology_id)?.versions || [], drafts, release))
    .filter(Boolean)
    .sort((first, second) => first.family.name.localeCompare(second.family.name, 'zh-CN') * (ascending ? 1 : -1));
  const current = Math.min(page, Math.max(0, Math.ceil(rows.length / 10) - 1));
  const scopeProblem = form && graphScopeProblem(sourceOf(form.source));
  const mismatch = form && sourceOf(form.source)?.workspace_ref?.ontology_id && form.ontology &&
    sourceOf(form.source).workspace_ref.ontology_id !== form.ontology;
  const formAlert = useRef(null);
  useEffect(() => {
    formAlert.current?.scrollIntoView({ block: 'nearest' });
  }, [error, scopeProblem, mismatch, creatingSource]);
  const eligible = (item) => item.mode !== 'none' && item.target?.mapping_requirement !== 'not_applicable' && item.provider !== 'dataagent';
  async function editSource() {
    setBusy(true); setError('');
    try { setCreatingSource(await api(`/data-sources/${form.source}`)); }
    catch (reason) { setError(reason.message); }
    finally { setBusy(false); }
  }
  if (creatingSource) return <SourceEditor record={creatingSource === true ? undefined : creatingSource} parentLabel="新建 Mapping" onDirty={registerDirty}
    onClose={() => setCreatingSource(false)} onSaved={async (item) => {
      setCatalog((previous) => ({ ...previous, sources: [...previous.sources.filter((row) => row.id !== item.id), item] }));
      refreshSources().catch(() => setLoadError('数据源已保存，其他页面的列表未同步，请刷新。'));
      if (eligible(item)) change({ source: item.id });
      else setError('数据源已保存，但不支持 Mapping。请选择其他参考数据源。');
      setCreatingSource(false);
    }} />;
  return <>
    <Heading title="Mapping 管理" actions={<Button variant="primary" icon="plus" disabled={loading || !catalog || busy} onClick={() => start()}>新建 Mapping</Button>}>
      草稿试查通过后可发布。首次发布为 V1.0，后续发布依次为 V1.1、V1.2。消费端不会自动切换版本。
    </Heading>
    {!form && !metadata && (loadError || error || packages.some((item) => item.failed)) && <Alert tone="red" action={<Button disabled={loading} onClick={refresh}>重新加载</Button>}>{loadError || error || '部分知识包同步失败'}</Alert>}
    {!catalog && loading && <CatalogSkeleton />}
    {catalog && <>
      <div className="mapping-filters"><input type="search" placeholder="搜索名称、描述或参考数据源" value={query} onChange={(event) => { setQuery(event.target.value); setPage(0); }} />
        <select aria-label="筛选知识包" value={pack} onChange={(event) => { setPack(event.target.value); setRelease(''); setPage(0); }}><option value="">全部知识包</option>{packages.map((item) => <option key={item.ontology_id} value={item.ontology_id}>{item.name}</option>)}</select>
        <select aria-label="筛选知识包版本" disabled={!pack} value={release} onChange={(event) => { setRelease(event.target.value); setPage(0); }}>
          <option value="">全部知识包版本</option>{packageOf(pack)?.releases.map((item) => <option key={item.release_id} value={item.release_id}>{item.version}</option>)}
        </select>
        <select aria-label="筛选参考数据源" value={source} onChange={(event) => { setSource(event.target.value); setPage(0); }}><option value="">全部参考数据源</option>{sources.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select>
        <Button onClick={() => { setQuery(''); setPack(''); setRelease(''); setSource(''); setPage(0); }}>重置</Button><Button icon="refresh" busy={loading} disabled={busy || loading} onClick={refresh}>刷新</Button></div>
      <section className="panel table-panel mapping-catalog" aria-busy={loading}><div className="table-scroll" inert={loading}><table className="plain-table">
        <thead><tr><th><button type="button" className="text-link" onClick={() => setAscending(!ascending)}>Mapping 名称 {ascending ? '↑' : '↓'}</button></th><th>关联知识包</th><th>参考数据源</th><th>版本与状态</th><th className="col-actions">操作</th></tr></thead>
        <tbody>{rows.slice(current * 10, current * 10 + 10).map(({ family, latest, pending: visibleDrafts, releaseId }) => {
          const item = packageOf(family.ontology_id);
          const pending = drafts.filter((draft) => draft.family_id === family.id);
          const parent = item?.versions.find((version) => version.family_id === family.id && version.status !== 'withdrawn');
          const withdrawn = item?.versions.some((version) => version.family_id === family.id && version.status === 'withdrawn' && (!release || version.base_release_id === release));
          const unchanged = pending.length === 1 && unchangedCopy(pending[0], parent, sourceOf(pending[0].data_source_id));
          return <tr key={family.id}><td><b>{family.name}</b><div className="muted">{family.description || '未填写描述'}</div></td>
            <td>{item?.name || '知识包不可用'}<div className="muted">{item?.releases.find((row) => row.release_id === releaseId)?.version}</div></td>
            <td>{sourceOf(family.data_source_id)?.name || '已删除'}</td>
            <td><div className="mapping-status">
              {!item || item.failed ? '暂时无法读取' : latest ? <span className="mapping-progress green">{latest.version_label} · 已发布</span>
                : visibleDrafts.length ? <DraftProgress item={visibleDrafts[0]} source={sourceOf(visibleDrafts[0].data_source_id)} />
                  : withdrawn ? '发布版本均已撤回' : '未发布'}
            </div></td>
            <td className="col-actions">
              <Button variant="text" disabled={busy || !item || item.failed} onClick={() => edit(family, pending, parent)}>{!pending.length || unchanged ? '编辑' : visibleDrafts.length ? '继续编辑' : '编辑其他包版本草稿'}</Button>
              <Button variant="text" disabled={busy} onClick={() => open(family, null, true)}>版本与对比</Button>
              <Button variant="text" disabled={busy} onClick={() => { setError(''); setMore({ family, pending, parent }); }}>更多</Button>
            </td></tr>;
        })}</tbody></table></div>{!rows.length && <Empty title={families.length ? '没有匹配的 Mapping' : '暂无 Mapping'}>{families.length ? '请调整筛选条件，或新建 Mapping。' : '配置数据源后，新建 Mapping 并生成草稿。'}</Empty>}</section>
      <div className="mapping-filters">共 {rows.length} 份<Button disabled={!current} onClick={() => setPage(current - 1)}>上一页</Button>{current + 1}<Button disabled={(current + 1) * 10 >= rows.length} onClick={() => setPage(current + 1)}>下一页</Button></div>
    </>}
    {more && <Modal title={more.family.name} onClose={() => setMore(null)}>
      <div className="option-list">
        <button className="option-row" onClick={() => { setMetadata(more.family); setMore(null); }}>编辑名称和描述</button>
        {!more.pending.length && <button className="option-row" onClick={() => { start(more.family, more.parent); setMore(null); }}>更换知识包版本或参考数据源</button>}
        {more.pending.length === 1 && <button className="option-row" onClick={() => { setDiscard({ family: more.family, draft: more.pending[0] }); setMore(null); }}>放弃未发布修改</button>}
        <button className="option-row remove-mapping" onClick={() => { setRemoving(more.family); setMore(null); }}>删除 Mapping</button>
      </div>
    </Modal>}
    {removing && <RemoveMapping family={removing} onClose={() => setRemoving(null)}
      onDeleted={() => { setRemoving(null); refresh(); }} />}
    {discard && <Modal title="放弃未发布修改？" onClose={() => !busy && setDiscard(null)} footer={<>
      <Button disabled={busy} onClick={() => setDiscard(null)}>取消</Button><Button busy={busy} onClick={async () => {
        setBusy(true);
        try { await api(`/mapping-drafts/${discard.draft.id}?revision=${discard.draft.revision}`, undefined, 'DELETE'); setDiscard(null); refresh(); }
        catch (reason) { setError(reason.message); } finally { setBusy(false); }
      }}>确认放弃</Button></>}>
      {sourceOf(discard.draft.data_source_id)?.revision !== discard.draft.data_source_revision && <p>参考数据源已删除或变更。放弃旧草稿后可重新选择数据源。</p>}
      <p>将删除「{discard.family.name}」的草稿，不影响已发布版本和消费端选用。</p>{error && <Alert tone="red">{error}</Alert>}
    </Modal>}
    {draftChoice && <Modal title="选择草稿" onClose={() => setDraftChoice(null)}>
      <div className="option-list">{draftChoice.pending.map((draft, index) => {
        const version = packageOf(draftChoice.family.ontology_id)?.releases.find((row) => row.release_id === draft.package_ref.release_id)?.version;
        return <button key={draft.id} type="button" className="option-row" onClick={() => {
          setDraftChoice(null); open(draftChoice.family, draft);
        }}><span className="option-text"><strong>草稿 {index + 1} · {sourceOf(draft.data_source_id)?.name || '数据源已删除'}</strong>
          <small>知识包 {version || '版本不可用'} · 修订 {draft.revision}</small></span></button>;
      })}</div>
    </Modal>}
    {metadata && <Modal title="编辑 Mapping 信息" onClose={() => { if (!busy) { setMetadata(null); setError(''); } }}
      footer={<><Button disabled={busy} onClick={() => { setMetadata(null); setError(''); }}>取消</Button>
        <Button variant="primary" busy={busy} disabled={busy || !metadata.name.trim()} onClick={saveDetails}>保存</Button></>}>
      <Field label="Mapping 名称" hint="修改适用于整组版本和草稿，已运行的评测保留原名。"><input maxLength={48} disabled={busy} value={metadata.name} onChange={(event) => setMetadata({ ...metadata, name: event.target.value })} /></Field>
      <Field label="描述（可选）"><textarea maxLength={100} disabled={busy} value={metadata.description} onChange={(event) => setMetadata({ ...metadata, description: event.target.value })} /></Field>
      {error && <Alert tone="red">{error}</Alert>}
    </Modal>}
    {form && <Modal title={form.family ? '编辑 Mapping' : '新建 Mapping'} onClose={() => { if (!busy) { setForm(null); setError(''); } }} footer={<><Button disabled={busy} onClick={() => { setForm(null); setError(''); }}>取消</Button><Button variant="primary" busy={busy} disabled={!form.name.trim() || !form.release || !form.source || !!mismatch || !!scopeProblem || busy} onClick={() => generate(form)}>{form.family ? '开始编辑' : '生成草稿'}</Button></>}>
      {form.parent && <p>基于 {form.parent.version_label} 编辑，保留人工修改。发布前不影响消费端。</p>}
      <div className="mapping-editor"><Field label="Mapping 名称"><input disabled={busy || !!form.family} maxLength={48} value={form.name} onChange={(event) => change({name: event.target.value})} /></Field>
        <Field label="描述（可选）"><textarea disabled={busy || !!form.family} maxLength={100} value={form.description} onChange={(event) => change({description: event.target.value})} /></Field>
        <Field label="关联知识包"><select disabled={busy || !!form.family} value={form.ontology} onChange={(event) => change({ontology: event.target.value, release: ''})}><option value="">请选择知识包</option>{packages.map((item) => <option key={item.ontology_id} value={item.ontology_id}>{item.name}</option>)}</select></Field>
        <Field label="知识包版本"><select disabled={busy || !form.ontology} value={form.release} onChange={(event) => change({release: event.target.value})}><option value="">请选择正式版本</option>{packageOf(form.ontology)?.releases.map((item) => <option key={item.release_id} value={item.release_id}>{item.version}</option>)}</select></Field>
        <Field label="参考数据源" hint="系统根据该数据源的结构生成 Mapping 草稿，并在此试查。评测和消费时可另选兼容的数据源。"><select disabled={busy} value={form.source} onChange={(event) => change({source: event.target.value})}><option value="">请选择参考数据源</option>{sources.filter(eligible).map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></Field>
        <ScopeSummary source={sourceOf(form.source)} ontologyId={form.ontology} onEdit={busy ? undefined : editSource} />
        {sourceOf(form.source)?.provider === 'nl2sql_template' && <Field label="手工表结构（可选）" hint="没有结构接口时，可填写表名和列名，试查仍会访问实际数据源。">
          <textarea rows={3} disabled={busy} placeholder={'{"items":["id","value"]}'} value={form.manual} onChange={(event) => change({ manual: event.target.value })} />
        </Field>}
        <Button disabled={busy} onClick={() => setCreatingSource(true)}>新建数据源</Button>
        {(error || scopeProblem || mismatch) && <div ref={formAlert}><Alert tone="red">{error || scopeProblem || '工作空间连接与关联知识包不一致，请更换参考数据源。'}</Alert></div>}</div>
    </Modal>}
    {editor && <MappingEditor {...editor} registerDirty={registerDirty} navigate={navigate} onEditVersion={(version) => {
      setEditor(null); refresh(); start(editor.family, version);
    }} onClose={() => { setEditor(null); refresh(); }} />}
  </>;
}
