import React, { useEffect, useRef, useState } from 'react';
import { DatasetSettings } from './DatasetSettings.jsx';
import { api, randomId } from './api.js';
import { ScopeSummary, SourceScope } from './SourceScope.jsx';
import { scopeErrors, emptySource, graphProvider, graphScopeKeys, scopeOf, packageReference, sourceFromRecord, sourcePayload,
  connectionTypes, directProviders, isSearchSource, providerName, sourcePurpose, workspaceSelection } from './domain.js';
import { Alert, Badge, Breadcrumb, Button, Confirm, Field, Heading, Icon, useAction } from './ui.jsx';

export function GraphScopeStatus({ check }) {
  if (!check) return null;
  const reused = check.import_state === 'unchanged';
  const blocked = !reused && check.boundary_relationship_count > 0;
  return (
    <Alert
      tone={blocked ? 'red' : check.node_count && !reused ? 'amber' : 'green'}
      title={reused ? '图数据与数据源一致' : blocked ? '发现跨范围关系，暂不能替换' : check.node_count ? '检测到旧图数据' : '当前范围没有旧图数据'}
    >
      {check.scope.workspace_property} = {check.scope.workspace_value}，
      {check.scope.ontology_property} = {check.scope.ontology_value}（同时匹配）。
      共 {check.node_count} 个节点、{check.relationship_count} 条范围内关系。
      {reused
        ? '开始评测时直接使用这份数据，不删除也不重新导入。'
        : blocked
        ? `另有 ${check.boundary_relationship_count} 条跨范围关系，请先处理这些关系或调整范围。`
        : check.node_count
          ? '开始评测时将再次检查，并询问是否删除旧数据后导入新数据。'
          : '开始评测时将再次检查后导入。'}
    </Alert>
  );
}

const MAPPING_ISSUE_LABELS = {
  declared_missing: '声明的来源表不在数据中',
  no_columns: '绑定的表没有一列能对上属性',
};
export function MappingConflicts({ details }) {
  const issues = details?.issues;
  if (details?.problems?.length) return (
    <Alert tone="red" title="知识包关系结构需要修正">
      <ul>{details.problems.map((problem, index) => <li key={index}>{problem}</li>)}</ul>
      {details.total > details.problems.length && <p>共 {details.total} 项，当前显示前 {details.problems.length} 项。</p>}
    </Alert>
  );
  if (!issues?.length) return null;
  return (
    <div className="mapping-preview mapping-conflicts">
      <div className="section-title">
        <h3>映射问题</h3>
        <Badge tone="red">{details.total ?? issues.length} 项</Badge>
      </div>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>对象</th>
              <th>声明或匹配的表</th>
              <th>问题</th>
              <th>缺失字段</th>
            </tr>
          </thead>
          <tbody>
            {issues.map((issue) => (
              <tr key={issue.object + issue.kind}>
                <td>{issue.object || '—'}</td>
                <td>
                  {issue.table || '—'}
                  {issue.candidates?.length > 0 && <small>可选：{issue.candidates.join('、')}</small>}
                </td>
                <td>{MAPPING_ISSUE_LABELS[issue.kind] || issue.message}</td>
                <td>
                  {issue.missing_columns?.length ? issue.missing_columns.join('、') : '—'}
                  {issue.missing_column_count > issue.missing_columns?.length && ` 等 ${issue.missing_column_count} 个`}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {details.total > issues.length && <p>当前显示前 {issues.length} 项。</p>}
      {!!details.available_tables?.length && (
        <p>当前数据表：{details.available_tables.join('、')}{details.table_count > details.available_tables.length && ` 等 ${details.table_count} 张`}</p>
      )}
      <p className="notice">请更换数据源、修正上传文件的表名或表头，或在建模中修正对象定义后重新发布。仅验证结构和语义时，可选择“不使用数据源”。</p>
    </div>
  );
}

export function SourcePreview({ preview, error, graph, onRetry }) {
  return (
    <div className="preview-action">
      {error ? (
        <>
          <Alert tone="red" title="数据源预览失败" action={
            <Button variant="text" onClick={onRetry}>
              重新预览
            </Button>
          }>{error.message}</Alert>
          <MappingConflicts details={error.details} />
        </>
      ) : !preview && (
        <p className="muted" role="status">正在预览{graph ? '图导入' : '数据映射'}…</p>
      )}
      <MappingPreview preview={preview} />
    </div>
  );
}

export function MappingPreview({ preview }) {
  if (!preview) return null;
  const objects = Array.isArray(preview.objects)
    ? preview.objects
    : Object.entries(preview.objects || {}).map(([name, value]) => ({ name, ...value }));
  // Objects the run cannot query fully, named above the table so they are not missed in a long list.
  const missing = objects.filter((o) => o.table && o.missing_columns?.length),
    unbound = objects.filter((o) => !o.table),
    issues = missing.length + unbound.length;
  return (
    <div className="mapping-preview">
      <div className="section-title">
        <h3>{preview.graph ? '图导入预览' : '映射预览'}</h3>
        {issues ? <Badge tone="amber">{issues} 项需要留意</Badge> : <Badge tone="green">准备就绪</Badge>}
      </div>
      {issues > 0 && (
        <Alert tone="amber">
          {[
            missing.length > 0 && missing.map((o) => `「${o.name}」缺字段 ${o.missing_columns.join('、')}`).join('；'),
            unbound.length > 0 && `${unbound.map((o) => `「${o.name}」`).join('')}没有绑定数据表`,
          ]
            .filter(Boolean)
            .join('；')}
          。可以继续评测，相关问题可能因为查不到数据而失败。
        </Alert>
      )}
      {preview.graph && (
        <div className="graph-counts">
          <div>
            <b>{preview.entity_count}</b>实体类型
          </div>
          <div>
            <b>{preview.instances}</b>实例
          </div>
          <div>
            <b>{preview.relationship_count}</b>关系
          </div>
        </div>
      )}
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>对象</th>
              <th>来源表</th>
              <th>字段匹配</th>
              {preview.graph && <th>实例</th>}
            </tr>
          </thead>
          <tbody>
            {objects.map((o) => (
              <tr key={o.name}>
                <td>{o.name}</td>
                <td>{o.table ? <code>{o.table}</code> : <Badge tone="amber">未绑定</Badge>}</td>
                <td>
                  {Array.isArray(o.matched_columns) ? o.matched_columns.length : o.matched_columns || 0} 列
                  {o.missing_columns?.length > 0 && <Badge tone="red">缺 {o.missing_columns.join('、')}</Badge>}
                </td>
                {preview.graph && <td>{o.instances}</td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {preview.relations?.map((r, i) => (
        <div className="relation-row" key={i}>
          {r.source}
          <span>— {r.relation} →</span>
          {r.target}
          <b>{r.instances == null ? '无法计算' : `${r.instances} 条关系`}</b>
        </div>
      ))}
      {preview.graph && !preview.relations?.length && (
        <p className="muted">未声明可执行关系，本轮仅导入节点。</p>
      )}
      {(preview.warnings || []).map((w, i) => (
        <Alert tone="amber" key={i}>
          {typeof w === 'string' ? w : '部分对象绑定需要确认'}
        </Alert>
      ))}
      {preview.truncated && (
        <Alert tone="amber">预览已截断，仅展示部分对象或关系。完整执行以本轮映射为准。</Alert>
      )}
    </div>
  );
}

function useWorkspaceConnections(enabled) {
  const [result, setResult] = useState({});
  const [revision, reload] = useState(0);
  useEffect(() => {
    if (!enabled) return;
    let active = true;
    setResult({});
    api('/workspace-connections').then(
      (response) => { if (active) setResult(response); },
      (error) => { if (active) setResult({ error: error.message }); },
    );
    return () => { active = false; };
  }, [enabled, revision]);
  return { ...result, refresh: () => reload((previous) => previous + 1) };
}

function WorkspaceSource({selected, changed, change, targets}) {
  const [space, setSpace] = useState(''), [filter, setFilter] = useState(''), [query, setQuery] = useState('');
  const items = targets.items || [];
  const spaces = new Map(items.map((item) => [item.workspace_id, item.workspace_name]));
  const rows = items.filter((item) => (!space || item.workspace_id === space) && (!filter || item.provider_id === filter)
    && [item.connection_name, item.workspace_name, providerName(item.provider_id)].join(' ').toLowerCase().includes(query.trim().toLowerCase()));
  return <div className="workspace-connection">
    <div className="mapping-filters">
      <select aria-label="筛选工作空间" value={space} onChange={(event) => setSpace(event.target.value)}>
        <option value="">全部工作空间</option>{[...spaces].map(([id, name]) => <option key={id} value={id}>{name}</option>)}
      </select>
      <select aria-label="筛选连接类型" value={filter} onChange={(event) => setFilter(event.target.value)}>
        <option value="">全部类型</option>{Object.entries(connectionTypes).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
      </select>
      <input type="search" placeholder="搜索工作空间或连接" value={query} onChange={(event) => setQuery(event.target.value)} />
      <Button onClick={targets.refresh}>刷新</Button>
    </div>
    {targets.error && <Alert tone="red">{targets.error}</Alert>}
    {targets.incomplete && <Alert tone="amber">部分工作空间读取失败，请刷新后重试。</Alert>}
    {changed && <Alert tone="amber">原连接已变更或不可用，请重新选择。</Alert>}
    {!targets.items && !targets.error && <p role="status">正在读取授权连接…</p>}
    {targets.items && !rows.length && <p>{items.length ? '没有匹配的连接' : '暂无可引用连接，请先在消费工作空间中配置数据源。'}</p>}
    {!!rows.length && <div className="table-scroll"><table className="plain-table"><thead><tr>
      <th>工作空间</th><th>连接名称</th><th>数据源类型</th><th>用途</th><th>选择</th>
    </tr></thead><tbody>{rows.map((item, index) => <tr key={`${item.workspace_id}:${item.ontology_id}:${item.target_ref}`}>
      {rows[index - 1]?.workspace_id !== item.workspace_id && <td rowSpan={rows.filter((row) => row.workspace_id === item.workspace_id).length}>{item.workspace_name}</td>}
      <td>{item.connection_name}</td><td>{providerName(item.provider_id)}</td><td>{sourcePurpose(item.purpose)}</td>
      <td><input type="radio" name="workspace-connection" aria-label={`选择 ${item.workspace_name} ${item.connection_name}`} checked={selected === item} onChange={() => change(item)} /></td>
    </tr>)}</tbody></table></div>}
    {selected && <p>已选：{selected.workspace_name} · {selected.connection_name} · {providerName(selected.provider_id)}</p>}
    {selected && <ScopeSummary source={{mode: 'workspace', provider: selected.provider_id, workspace_ref: workspaceSelection(selected, [selected], '')}} />}
  </div>;
}

export function SourceEditor({ record, packageRef, onSaved, onClose, onDirty, parentLabel = '数据源' }) {
  const [form, setForm] = useState(record ? sourceFromRecord(record) : emptySource());
  const [preview, setPreview] = useState(null),
    [graphCheck, setGraphCheck] = useState(null),
    [dirty, setDirty] = useState(false),
    [discard, setDiscard] = useState(false);
  const [uploads, setUploads] = useState([]),
    [testing, setTesting] = useState(false),
    [testResult, setTestResult] = useState(null),
    [testError, setTestError] = useState('');
  const [scopeSubmitted, setScopeSubmitted] = useState(false);
  const editor = useRef(null);
  const { busy, error, setError, details, act } = useAction(),
    file = useRef(null),
    revision = useRef(0),
    mounted = useRef(true),
    uploadLock = useRef(false),
    testController = useRef(null),
    onDirtyRef = useRef(onDirty);
  onDirtyRef.current = onDirty;
  useEffect(() => {
    if (error) editor.current?.querySelector('[role="alert"]')?.scrollIntoView({ block: 'center' });
  }, [error]);
  useEffect(() => {
    onDirtyRef.current?.(dirty);
    return () => onDirtyRef.current?.(false);
  }, [dirty]);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      testController.current?.abort();
    };
  }, []);
  const [schemas, setSchemas] = useState([]), [schemaError, setSchemaError] = useState('');
  useEffect(() => {
    let active = true;
    api('/connection-schemas').then(({items}) => { if (active) setSchemas(items); },
      (reason) => { if (active) setSchemaError(reason.message); });
    return () => { active = false; };
  }, []);
  const schema = schemas.find((item) => item.name === form.provider);
  const dynamic = form.purpose === 'search' || !['neo4j', 'nl2sql_http', 'nl2sql_template'].includes(form.provider);
  const graph = form.provider === 'neo4j' && !dynamic;
  const graphConnection = graphProvider(form.provider);
  const readScope = useRef(null);
  const [workspaceStatus, setWorkspaceStatus] = useState('missing');
  const suggested = useRef('');
  const ref = form.workspace_ref || {};
  const connections = useWorkspaceConnections(form.mode === 'workspace');
  const targets = packageRef ? { ...connections, items: connections.items?.filter((item) => !isSearchSource(item)) } : connections;
  const providers = directProviders.filter((key) => {
    const entry = schemas.find((item) => item.name === key);
    return entry ? !packageRef || entry.purposes.includes('business') : ['neo4j', 'nl2sql_http', 'nl2sql_template'].includes(key);
  });
  const selected = targets.items?.find((item) => item.workspace_id === ref.workspace_id && item.ontology_id === ref.ontology_id
    && item.purpose === ref.purpose && item.target_ref === ref.target_ref && item.source_revision === ref.source_revision);
  const selection = selected && workspaceSelection(ref, [selected], '');
  function chooseWorkspace(item) {
    const name = `${item.workspace_name} · ${item.connection_name}`.slice(0, 64);
    change({workspace_ref: workspaceSelection(item, [item], ''), ...(!form.name || form.name === suggested.current ? { name } : {})});
    suggested.current = name;
  }
  function change(patch) {
    setError('');
    if (patch.mode || 'import_data' in patch) setScopeSubmitted(false);
    testController.current?.abort();
    revision.current += 1;
    setDirty(true);
    setPreview(null);
    setGraphCheck(null);
    setTestResult(null);
    setTestError('');
    setForm((f) => ({ ...f, ...patch }));
  }
  function connection(key, value) {
    change({ connection: { ...form.connection, [key]: value,
      ...(key === 'ontology_property' && !value.trim() ? { ontology_value: '' } : {}) } });
  }
  function toggleImport(enabled) {
    if (enabled) readScope.current = Object.fromEntries(graphScopeKeys.map((key) => [key, form.connection[key] || '']));
    setWorkspaceStatus('missing');
    const next = enabled ? { workspace_value: '', ontology_value: '', ontology_property: form.connection.ontology_property?.trim() || 'd2o_ontology_id' } : readScope.current;
    change({ import_data: enabled, connection: { ...form.connection, ...next } });
  }
  function provider(value, requestedPurpose) {
    readScope.current = null;
    const purposes = schemas.find((item) => item.name === value)?.purposes;
    const purpose = requestedPurpose || (purposes?.length === 1 ? purposes[0] : 'business');
    change(
      {
        mode: 'connection', provider: value, purpose, configured_secrets: [],
        import_data: false,
        secret_configured: false,
        connection: purpose === 'business' && ['neo4j', 'nl2sql_http', 'nl2sql_template'].includes(value)
          ? emptySource().connection : graphProvider(value) ? scopeOf({provider: value}) : {},
      },
    );
  }
  function close() {
    if (busy || uploadLock.current) return;
    if (dirty) setDiscard(true);
    else onClose();
  }
  async function testConnection() {
    if (testController.current) return;
    const controller = new AbortController();
    testController.current = controller;
    const version = revision.current;
    setTesting(true);
    setTestResult(null);
    setTestError('');
    try {
      const result = await api('/data-source-tests', {
        provider: form.provider,
        purpose: form.purpose || 'business',
        connection: sourcePayload(form).connection,
        data_source_id: form.id || '',
      }, 'POST', true, 'json', undefined, { signal: controller.signal });
      if (mounted.current && revision.current === version) setTestResult(result);
    } catch (error) {
      if (mounted.current && revision.current === version && !controller.signal.aborted)
        setTestError(error.message);
    } finally {
      if (testController.current === controller) testController.current = null;
      if (mounted.current) setTesting(false);
    }
  }
  async function upload(files) {
    if (uploadLock.current) return;
    if (
      form.input_ids.length + files.length > 20 ||
      files.some((f) => f.size > 50 * 1024 * 1024) ||
      files.reduce(
        (n, f) => n + f.size,
        form.inputs.reduce((n, f) => n + (f.size || 0), 0),
      ) >
        50 * 1024 * 1024
    ) {
      setUploads([
        { name: '文件检查', state: 'error', error: '每源最多 20 个文件，单文件与合计不得超过 50 MiB' },
      ]);
      return;
    }
    uploadLock.current = true;
    try {
      for (const value of files) {
        if (!/\.(csv|xlsx)$/i.test(value.name)) {
          setUploads((u) => [...u, { name: value.name, state: 'error', error: '仅支持 CSV / XLSX' }]);
          continue;
        }
        const key = randomId();
        setUploads((u) => [...u, { key, name: value.name, state: 'uploading' }]);
        try {
          const data = new FormData();
          data.append('file', value);
          const item = await api('/inputs', data);
          if (!mounted.current) break;
          setForm((f) => ({ ...f, input_ids: [...f.input_ids, item.id], inputs: [...f.inputs, item] }));
          setDirty(true);
          setPreview(null);
          setGraphCheck(null);
          revision.current += 1;
          setUploads((u) => u.filter((f) => f.key !== key));
        } catch (e) {
          if (mounted.current)
            setUploads((u) => u.map((f) => (f.key === key ? { ...f, state: 'error', error: e.message } : f)));
        }
      }
    } finally {
      // The editor's buttons read this lock; an unexpected error must not leave them disabled.
      uploadLock.current = false;
    }
  }
  async function save(makePreview = false) {
    if (!form.name.trim()) throw new Error('请填写数据源名称');
    if (form.mode === 'connection' && graphConnection) {
      const problem = Object.values(scopeErrors(form, form.connection))[0];
      if (form.import_data && workspaceStatus === 'creating') throw new Error('请先完成或取消新建工作空间');
      if (problem) {
        setScopeSubmitted(true);
        requestAnimationFrame(() => {
          const invalid = editor.current?.querySelector('.connection-scope [aria-invalid="true"]');
          invalid?.focus({ preventScroll: true });
          invalid?.scrollIntoView({ block: 'center' });
        });
        return;
      }
      if (form.import_data && workspaceStatus !== 'ready') throw new Error('请确认导入工作空间可用后再保存');
    }
    if (
      (form.mode === 'dataset' || (form.mode === 'connection' && graph && form.import_data)) &&
      !form.input_ids.length
    )
      throw new Error('请至少上传一份数据表');
    revision.current += 1;
    testController.current?.abort();
    const result = await api(
      form.id ? `/data-sources/${form.id}` : '/data-sources',
      sourcePayload(form.mode === 'workspace' ? { ...form, workspace_ref: selection } : form),
      form.id ? 'PUT' : 'POST',
    );
    const saved = await api(`/data-sources/${result.id}`);
    setForm(sourceFromRecord(saved));
    setGraphCheck(null);
    setDirty(false);
    onDirtyRef.current?.(false);
    setUploads((items) => items.filter((item) => item.state !== 'error'));
    await onSaved(saved, !makePreview);
    if (makePreview) {
      const data = await api('/data-source-previews', {
        data_source_id: saved.id,
        package_ref: packageReference(packageRef),
      });
      setPreview(data);
      if (graph && form.import_data) await inspectGraph(saved.id);
    }
  }
  async function inspectGraph(sourceId) {
    if (sourceId === undefined && (dirty || !form.id)) throw new Error('请先保存当前数据源配置，再检查旧图数据');
    const version = revision.current;
    const check = await api('/graph-import-checks', {
      data_source_id: sourceId || form.id,
      package_ref: packageReference(packageRef),
    });
    if (mounted.current && version === revision.current) setGraphCheck(check);
  }
  const configField = (key, label, options = {}) => (
    <Field label={label} hint={options.hint}>
      <input
        value={form.connection[key] || ''}
        onChange={(e) => connection(key, e.target.value)}
        autoComplete="off"
        {...options.input}
      />
    </Field>
  );
  return (
    <>
      <Breadcrumb
        parent={parentLabel}
        current={form.id ? '编辑数据源配置' : '新建数据源配置'}
        onBack={close}
        disabled={busy || uploadLock.current}
      />
      <Heading title={form.id ? '编辑数据源配置' : '新建数据源配置'}>
        配置连接与数据文件，问答评测仅使用业务数据源。
      </Heading>
      <section ref={editor} className="panel definition-editor">
        {error && <Alert tone="red">{error}</Alert>}
        {error && <MappingConflicts details={details} />}
        <div className="segmented modes">
          {[
            ['connection', 'link', '独立连接'],
            ['workspace', 'box', '工作空间连接'],
            ['dataset', 'upload', '上传文件'],
            ...(record?.mode === 'none' ? [['none', 'box', '不使用数据源']] : []),
          ].map(([mode, name, title]) => (
            <button
              key={mode}
              type="button"
              aria-pressed={form.mode === mode}
              className={form.mode === mode ? 'selected' : ''}
              disabled={uploadLock.current}
              onClick={() => {
                if (mode === form.mode) return;
                if (mode === 'connection' && !providers.includes(form.provider)) provider('nl2sql_http');
                else change({ mode });
              }}
            >
              <Icon name={name} />
              {title}
            </button>
          ))}
        </div>
        {form.mode === 'dataset' && <DatasetSettings compact />}
        <div className="form-grid">
          <Field label="数据源名称 *">
            <input maxLength={64} value={form.name} onChange={(event) => { suggested.current = ''; change({ name: event.target.value }); }} />
          </Field>
          {form.mode === 'connection' && <Field label="数据源类型 *">
            <select value={form.provider} onChange={(event) => provider(event.target.value)}>
              {providers.map((key) => <option key={key} value={key}>{providerName(key)}</option>)}
            </select>
          </Field>}
          {form.mode === 'workspace' && <WorkspaceSource selected={selected} targets={targets}
            changed={Boolean(ref.target_ref && targets.items && !selected)} change={chooseWorkspace} />}
        </div>
        {form.mode === 'none' && (
          <Alert title="仅使用知识包作答">验证结构与语义，不查询数据，也不生成数据映射。</Alert>
        )}
        {form.mode === 'connection' && (
          <>
            <div className="form-grid">
              {!packageRef && schema?.purposes.length > 1 && <Field label="数据源用途">
                <select value={form.purpose || 'business'} onChange={(event) => provider(form.provider, event.target.value)}>
                  {schema.purposes.map((purpose) => <option key={purpose} value={purpose}>{sourcePurpose(purpose)}</option>)}
                </select>
              </Field>}
              {dynamic ? !schema ? <Alert tone={schemaError ? 'red' : 'amber'}>{schemaError || '正在读取连接参数…'}</Alert> : schema.fields.filter((field) => !graphConnection || !graphScopeKeys.includes(field.name)).map((field) => {
                const value = form.connection[field.name] ?? field.default ?? '';
                return <Field key={field.name} label={`${field.label}${field.required ? ' *' : ''}`}>
                  {field.type === 'bool' ? <input type="checkbox" checked={Boolean(value)} onChange={(event) => connection(field.name, event.target.checked)} />
                    : field.options ? <select value={value} onChange={(event) => connection(field.name, event.target.value)}>
                      {field.options.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
                    </select> : <input autoComplete="off" name={field.name} value={value}
                      type={field.secret ? 'password' : ['int', 'float'].includes(field.type) ? 'number' : 'text'}
                      min={field.min} max={field.max} step={field.step}
                      placeholder={form.configured_secrets?.includes(field.name) ? '已配置；留空沿用' : field.placeholder}
                      onChange={(event) => connection(field.name, event.target.value && event.target.type === 'number' ? Number(event.target.value) : event.target.value)} />}
                </Field>;
              }) : graph ? (
                <>
                  {configField('uri', 'Neo4j URL *', {
                    input: { placeholder: 'bolt://service.example.net:7687' },
                  })}
                  {configField('database', 'Database')}
                  {configField('username', 'User *')}
                  {configField('password', 'Password *', {
                    input: {
                      type: 'password',
                      placeholder: form.secret_configured ? '已保存；留空沿用' : '请输入密码',
                    },
                  })}
                </>
              ) : (
                <>
                  {configField('url', '数据服务 URL *', {
                    input: { placeholder: 'https://service.example.net' },
                  })}
                  {configField('scene', 'Scene / 数据库 *')}
                  {configField('token', 'Token', {
                    input: {
                      type: 'password',
                      placeholder: form.secret_configured ? '已配置；留空沿用' : '请输入访问凭据',
                    },
                  })}
                </>
              )}
            </div>
            {graphConnection && <SourceScope key={form.provider} form={form} change={connection} submitted={scopeSubmitted}
              busy={busy} onStatus={setWorkspaceStatus} onImport={graph ? toggleImport : undefined} />}
            {graph ? (
              <>
                <Button icon="link" busy={testing} disabled={busy} onClick={testConnection}>测试连接</Button>
                {testError && <Alert tone="red">{testError}</Alert>}
                {testResult && <Alert tone="green">{testResult.message}</Alert>}
                {form.import_data && (
                  <Alert title="评测前导入图数据">
                    仅替换同时匹配工作空间和知识包的数据。若已有数据，评测开始前需确认删除并重新导入。
                  </Alert>
                )}
                {form.import_data && packageRef && (
                  <>
                    <Button
                      busy={busy}
                      disabled={dirty || !form.id || !form.connection.workspace_value || uploadLock.current}
                      onClick={() => act(() => inspectGraph())}
                    >
                      检查旧图数据
                    </Button>
                    <GraphScopeStatus check={graphCheck} />
                  </>
                )}
                {form.import_data && !packageRef && (
                  <p className="help-text">在新建评测中选定知识包后，检查此范围的旧数据并确认替换。</p>
                )}
              </>
            ) : (
              <>
                <div className="section-title">
                  <h3>连接测试</h3>
                  <Button icon="link" busy={testing} disabled={busy} onClick={testConnection}>
                    测试连接
                  </Button>
                </div>
                {testError && <Alert tone="red" title="连接测试失败">{testError}</Alert>}
                {testResult && <Alert tone="green">{testResult.message}</Alert>}
                <p className="help-text">连接测试仅检查服务是否可访问，不会选用 Mapping。</p>
              </>
            )}
          </>
        )}
        {(form.mode === 'dataset' || (form.mode === 'connection' && graph && form.import_data)) && (
          <>
            <button
              type="button"
              className="upload-zone"
              onClick={() => file.current.click()}
              disabled={uploadLock.current}
              onDragOver={(e) => e.preventDefault()}
              onDrop={(e) => {
                e.preventDefault();
                upload([...e.dataTransfer.files]);
              }}
            >
              <Icon name="upload" />
              <strong>拖拽文件到此处，或点击选择文件</strong>
              <small>CSV / XLSX · 最多 20 个文件 · 单文件及合计不超过 50 MiB</small>
            </button>
            <input
              type="file"
              hidden
              multiple
              ref={file}
              accept=".csv,.xlsx"
              onChange={(e) => {
                const files = [...e.target.files];
                e.target.value = '';
                upload(files);
              }}
            />
            <div className="upload-list">
              {form.inputs.map((f) => (
                <div key={f.id}>
                  <Icon name="set" />
                  <span>{f.name}</span>
                  <small>{(f.size / 1024).toFixed(1)} KB · 已上传</small>
                  <Button
                    icon="close"
                    variant="icon-only ghost"
                    aria-label={`移除 ${f.name}`}
                    disabled={uploadLock.current}
                    onClick={() =>
                      change({
                        inputs: form.inputs.filter((item) => item.id !== f.id),
                        input_ids: form.input_ids.filter((id) => id !== f.id),
                      })
                    }
                  />
                </div>
              ))}
              {uploads.map((u, i) => (
                <div key={u.key || i} className={u.state === 'error' ? 'danger' : ''}>
                  <Icon name={u.state === 'error' ? 'info' : 'refresh'} />
                  <span>{u.name}</span>
                  <small>{u.error || '上传中…'}</small>
                  <Button variant="text" onClick={() => file.current.click()} disabled={u.state !== 'error'}>
                    {u.state === 'error' ? '重新选择' : ''}
                  </Button>
                </div>
              ))}
            </div>
            {form.inputs.length > 0 && (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>识别到的表</th>
                      <th>字段</th>
                    </tr>
                  </thead>
                  <tbody>
                    {form.inputs.flatMap((f) =>
                      Object.entries(f.tables || {}).map(([name, columns]) => (
                        <tr key={`${f.id}-${name}`}>
                          <td>{name}</td>
                          <td>{columns.join('、')}</td>
                        </tr>
                      )),
                    )}
                  </tbody>
                </table>
              </div>
            )}
            <p className="help-text">
              {graph
                ? '保存配置与预览不写入数据库。发起评测时先检查旧图数据，确认替换后才删除并导入新数据。'
                : '保存配置与预览不写入数据库；发起评测后才执行导入。'}
            </p>
            {packageRef && (
              <Button
                busy={busy}
                disabled={!form.input_ids.length || uploadLock.current}
                onClick={() => act(() => save(true))}
              >
                保存并预览{graph ? '图导入' : '映射'}
              </Button>
            )}
            {!packageRef && <p className="help-text">在新建评测中选择知识包版本后可预览映射。</p>}
            <MappingPreview preview={preview} />
          </>
        )}
        <div className="editor-save">
          <span className="muted">{dirty ? '配置修改尚未保存' : form.id ? '已保存配置' : '配置尚未保存'}</span>
          <div className="actions">
            <Button onClick={close} disabled={busy || uploadLock.current}>
              取消
            </Button>
            <Button
              variant="primary"
              busy={busy}
              disabled={uploads.some((u) => u.state === 'uploading') || (form.mode === 'workspace' && !selection)}
              onClick={() => act(() => save())}
            >
              保存并继续
            </Button>
          </div>
        </div>
      </section>
      {discard && (
        <Confirm
          title="放弃未保存的数据源配置？"
          label="放弃修改"
          onClose={() => setDiscard(false)}
          onConfirm={async () => {
            onDirtyRef.current?.(false);
            onClose();
          }}
        >
          <p>当前配置修改尚未保存，关闭后将丢失这些修改。</p>
        </Confirm>
      )}
    </>
  );
}
