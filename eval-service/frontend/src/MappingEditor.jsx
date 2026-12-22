import { useEffect, useId, useRef, useState } from 'react';
import { allPages, api, requestId } from './api.js';
import { ScopeSummary } from './SourceScope.jsx';
import { availableColumns, columnDetails, isSearchSource, mappingVerificationRuns, runStartTime, mappingColumns, mappingColumnEdits, mappingDiffRows, validSourceField, draftProgress, publicationLabel, trialDeadline, unchangedCopy } from './domain.js';
import { Alert, Button, Field, Modal, Segmented } from './ui.jsx';

const issueLabels = {
  primary_key_required: '缺少可靠主键，请在建模侧补充后重新发布',
  ambiguous_resource: '找到多个可能的数据来源，请选一个',
  unmatched_resource: '请选择数据来源，并检查主键对应的字段',
  unmatched_fields: '请补充对应的数据源字段',
  unresolved_edit: '知识包字段或数据源资源已变更，请重新匹配',
  duplicate_column: '多个字段指向同一列，请调整绑定',
  resource_conflict: '手工指定的列不属于同一资源，请还原或重新指定',
  type_mismatch: '业务类型与目标字段类型不兼容',
};

function OperationBinding({ draft, name, busy, save, pending, mark }) {
  const object = draft.mapping.objects[name];
  const operations = draft.operations?.[object.resource] || [];
  const rules = draft.binding_extension?.objects || {};
  const [operationId, setOperationId] = useState(rules[name]?.operation_id || '');
  const [parameters, setParameters] = useState(rules[name]?.parameters || {});
  const operation = operations.find((item) => item.id === operationId);
  const complete = operation?.required.some((group) => group.every((key) => parameters[key]?.field));
  function submit() {
    const objects = { ...rules };
    if (operation) objects[name] = { operation_id: operationId, parameters, items_path: operation.items_path };
    else delete objects[name];
    save(Object.keys(objects).length ? { version: 'api-v1', objects } : null);
  }
  return <section>
    <Field label="查询接口" hint="仅在多个接口提供相同字段时需要指定。">
      <select value={operationId} disabled={busy} onChange={(event) => { mark('接口绑定'); setOperationId(event.target.value); setParameters({}); }}>
        <option value="">由系统自动选择</option>
        {operations.map((item) => <option value={item.id} key={item.id}>{item.id} · {item.items_path}</option>)}
      </select>
    </Field>
    {operation?.parameters.map((key) => <Field key={key} label={`输入参数 ${key}`}>
      <select value={parameters[key]?.field || ''} disabled={busy} onChange={(event) => {
        const values = { ...parameters };
        if (event.target.value) values[key] = { field: event.target.value }; else delete values[key];
        mark('接口绑定'); setParameters(values);
      }}><option value="">未指定</option>{Object.keys(object.fields).map((field) => <option key={field}>{field}</option>)}</select>
    </Field>)}
    {operation && !complete && <p>请绑定一组必填参数：{operation.required.map((group) => group.join('、')).join(' 或 ')}</p>}
    {pending && <>
      <Button data-draft-save disabled={busy || (!!operationId && !complete)} onClick={submit}>保存接口设置</Button>
      <Button disabled={busy} onClick={() => { setOperationId(rules[name]?.operation_id || ''); setParameters(rules[name]?.parameters || {}); mark(''); }}>取消修改</Button>
    </>}
  </section>;
}

function ColumnInput({ label, columns, current, disabled, pending, mark, save, unused, types, comments, table, owners }) {
  const list = useId();
  const [text, setText] = useState('');
  const [open, setOpen] = useState(false);
  const [above, setAbove] = useState(false);
  function showOptions(input) {
    const bounds = input.closest('.dialog-body').getBoundingClientRect();
    const field = input.getBoundingClientRect();
    setAbove(bounds.bottom - field.bottom < 270 && field.top - bounds.top > bounds.bottom - field.bottom);
    setOpen(true);
  }
  const options = columns.filter((column) => !pending || column.toLowerCase().includes(text.trim().toLowerCase()));
  function choose(value) {
    setText(value);
    mark(value === (current || '') ? '' : '字段修改');
    setOpen(false);
  }
  const valid = validSourceField(text);
  const details = current && !pending && columnDetails(types?.[current], comments?.[current]);
  return <div className="mapping-input" onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false); }}>
    <input type="text" role="combobox" aria-controls={list} aria-expanded={open} aria-label={label} autoComplete="off" placeholder="输入或选择字段名"
      disabled={disabled} value={pending ? text : current || ''}
      onFocus={(event) => { event.target.select(); showOptions(event.target); }} onClick={(event) => showOptions(event.target)}
      onChange={(event) => { showOptions(event.target); setText(event.target.value); mark(event.target.value === (current || '') ? '' : '字段修改'); }}
      onKeyDown={(event) => {
        if (event.key === 'Escape' && (open || pending)) { event.preventDefault(); event.stopPropagation(); setOpen(false); }
        if (event.key === 'Enter' && pending && valid && !event.nativeEvent.isComposing) {
          event.preventDefault(); setOpen(false); save(text.trim());
        }
      }} />
    {open && !!options.length && <div className="mapping-columns" data-above={above} id={list} role="listbox" aria-label={`${table} 的字段`}>
      <strong>{table} 的字段</strong><div><span>字段名</span><span>类型</span><span>备注</span></div>
      {options.map((column) => <button key={column} role="option" type="button" aria-selected={column === current}
        onMouseDown={(event) => event.preventDefault()} onClick={() => choose(column)}>
        <span>{column}</span><span>{types?.[column] || '—'}</span>
        <span>{[comments?.[column], owners[column] && `已被 ${owners[column]} 使用`].filter(Boolean).join(' · ') || '—'}</span>
      </button>)}
    </div>}
    {details && <small>{details}</small>}
    {!current && !pending && unused.length === 1 && <small>尚未使用的字段：<button className="text-link" type="button" disabled={disabled}
      onClick={() => {setText(unused[0]); mark('字段修改');}}>{unused[0]}</button></small>}
    {pending && <>
      {!valid ? <small role="status">限 1～64 个汉字、字母、数字或下划线，不能以数字开头。</small>
        : !columns.includes(text.trim()) && <small role="status">不在候选列表中，可保存后试查。</small>}
      <Button data-draft-save variant="primary" disabled={!valid || disabled} onClick={() => save(text.trim())}>保存</Button>
      <Button disabled={disabled} onClick={() => mark('')}>取消</Button>
    </>}
  </div>;
}

function ObjectEditor({ draft, name, definition, edit, busy, saveOperation, query, initiallyOpen, pending, mark, pendingOnly }) {
  const mapped = draft.mapping.objects[name];
  const [selected, select] = useState('');
  const [editing, setEditing] = useState('');
  const issues = draft.issues.filter((item) => item.object === name);
  const problems = draft.checks.trial.problems?.filter((item) => item.object === name) || [];
  const problemFields = new Set([...issues.flatMap((item) => item.fields || []), ...problems.map((item) => item.field)]);
  const needsSource = !mapped || issues.some((item) => !item.fields?.length || item.fields.includes(''));
  const sourceLabel = draft.graph_import ? '导入表' : ({ graph: '图节点类型', api: '接口数据集' })[draft.mode] || '数据表';
  const edits = draft.effective_edits.filter((item) => item.object === name);
  const resource = edits.find((item) => item.field === '');
  const mappedTable = draft.graph_import ? mapped?.sources[0]?.resource : mapped?.resource;
  const savedTable = resource?.table || mappedTable || edits.find((item) => item.op === 'set_column')?.table || '';
  const table = selected || savedTable;
  const unused = availableColumns(draft.tables[table] || [], mapped?.fields);
  const protectedFields = draft.protected_fields?.[name];
  function restore() {
    select('');
    edit({ op: 'reset_field', object: name, field: '' });
  }
  if (definition.source_intent === 'none') return <p className="mapping-muted">{name} · 无需连接数据源</p>;
  if (resource?.op === 'exclude_object') return <p>{name} · 已跳过：{resource.reason} <Button disabled={busy} onClick={restore}>恢复对象</Button></p>;
  const fields = Object.entries(definition.fields).filter(([field, spec]) => spec.stored &&
    (!pendingOnly || needsSource || problemFields.has(field)) && (!query ||
      [name, mappedTable, field, draft.field_names?.[name]?.[field], mapped?.fields[field]?.source, mapped?.fields[field]?.source_column]
        .some((value) => value?.toLowerCase().includes(query))));
  return <details open={initiallyOpen || !!query} className="mapping-object" data-pending={!!pending}>
    <summary><strong>{name}</strong><small>{savedTable ? `${sourceLabel}：${savedTable}` : '尚未匹配数据来源'}</small>
      <span>{issues.length || problems.length ? '待处理' : `已配置 ${Object.keys(mapped?.fields || {}).length} 个字段`}</span>
    </summary>
    {issues.filter((issue) => issue.code !== 'unmatched_fields' && issue.code !== 'unresolved_edit').map((issue) =>
      <p key={issue.code} className="mapping-hint">{issueLabels[issue.code] || '请核对字段匹配'}</p>)}
    <div className="mapping-source">
    <Field label={sourceLabel}>
      <select disabled={busy || (!!pending && !selected)} value={table} onChange={(event) => {
        const next = event.target.value === savedTable ? '' : event.target.value;
        select(next); mark(next ? '资源选择' : '');
      }}>
        <option value="" disabled>请选择</option>
        {Object.keys(draft.tables).map((key) => <option key={key}>{key}</option>)}
      </select>
    </Field>
    {(selected || needsSource) && <Button data-draft-save={selected || undefined} disabled={busy || !table || resource?.table === table || (!!pending && !selected)} onClick={async () => {
      if (await edit({ op: 'set_resource', object: name, field: '', table })) select('');
    }}>应用</Button>}
    {selected && <Button disabled={busy} onClick={() => { select(''); mark(''); }}>取消选择</Button>}
    {resource && <Button disabled={busy || !!pending} onClick={restore}>恢复自动选择</Button>}
    {!protectedFields && !edits.length && <Button disabled={busy || !!pending} onClick={() => edit({ op: 'exclude_object', object: name, field: '', reason: '本版本不映射该对象' })}>不映射此对象</Button>}
    {mapped && draft.mode === 'api' && <OperationBinding key={`${name}:${draft.revision}`} {...{ draft, name, mark }}
      busy={busy || (!!pending && pending !== '接口绑定')} pending={pending === '接口绑定'} save={saveOperation} />}
    </div>
    {!!fields.length && <table className="mapping-fields"><thead><tr><th>知识包字段</th><th><span className="mapping-label">数据源字段<Help>{draft.mode === 'api' ? '可直接输入字段名。试查以网关对外提供的字段为准，不修改源数据。' : '可选择候选字段或输入新字段名。保存只修改 Mapping，不修改数据源。'}</Help></span></th><th>操作</th></tr></thead><tbody>
      {fields.map(([field]) => {
        const primary = definition.primary_key.includes(field);
        const override = edits.find((item) => item.field === field);
        const rule = mapped?.fields[field];
        const column = override?.table === table ? override.column : mappedTable === table ? rule?.source_column || rule?.source : '';
        const change = (op, args) => edit({ op, object: name, field, ...args });
        const changing = pending === '字段修改' && editing === field;
        const protectedField = primary || protectedFields?.includes(field);
        const businessName = draft.field_names?.[name]?.[field];
        return <tr key={field} className={problemFields.has(field) ? 'mapping-unmatched' : ''}><td>{businessName || field}
          <small>{[businessName && field, definition.fields[field].type].filter(Boolean).join(' · ')}</small>
          {protectedField && <small>{primary ? '主键，必须匹配' : '用于关联其他对象，必须匹配'}</small>}</td><td>
          {override?.op === 'exclude_field' ? `已跳过：${override.reason}` :
            <ColumnInput label={`${name}.${field}`} current={column} columns={draft.tables[table] || []} pending={changing} unused={unused}
              types={draft.column_types?.[table]} comments={draft.column_comments?.[table]}
              table={table} owners={Object.fromEntries(Object.entries(mapped?.fields || {}).filter(([key]) => key !== field && mappedTable === table)
                .map(([key, item]) => [item.source_column || item.source, draft.field_names?.[name]?.[key] || key]))}
              disabled={!table || busy || (!!pending && !changing)} mark={(action) => { setEditing(field); mark(action); }}
              save={(value) => change('set_column', { table, column: value })} />}
        </td><td>{override ? <Button disabled={busy || !!pending} onClick={() => change('reset_field')}>恢复自动匹配</Button>
          : !protectedField && <button type="button" className="text-link" disabled={busy || !!pending} onClick={() => change('exclude_field', { reason: '本版本不映射该字段' })}>不映射</button>}</td></tr>;
      })}
    </tbody></table>}
  </details>;
}

function useTrialValid(trial) {
  const deadline = trialDeadline(trial);
  const [, setTime] = useState(0);
  useEffect(() => {
    if (!deadline) return;
    const timer = setTimeout(() => setTime(Date.now()), Math.max(0, deadline - Date.now()));
    return () => clearTimeout(timer);
  }, [deadline]);
  return deadline > Date.now();
}

function DraftRun({ item, navigate, busy }) {
  const valid = useTrialValid(item.checks?.trial);
  if (!valid) return null;
  return <Button disabled={busy} onClick={() => navigate(`/new?${new URLSearchParams({
    ontology_id: item.package_ref.ontology_id, release_id: item.package_ref.release_id,
    draft_id: item.id, draft_revision: item.revision,
  })}`)}>发起评测</Button>;
}

export function DraftProgress({ item, source }) {
  const trial = item.checks?.trial;
  useTrialValid(trial);
  const status = source?.revision === item.data_source_revision ? draftProgress(trial)
    : { label: '需重新生成', tone: 'red' };
  return <span className={`mapping-progress ${status.tone}`}>草稿 · {status.label}</span>;
}

function Help({ children }) {
  return <button type="button" className="mapping-help" aria-label={children}>?
    <span role="tooltip">{children}</span>
  </button>;
}

const changeLabels = { field: '字段', primary_key: '主键', resource: '目标资源', input_resource: '导入来源',
  added: '新增对象', removed: '移除对象', policy: '访问规则', operation: '接口操作', provider_alias: '数据源别名' };

function changeLabel(item) {
  if (item.kind === 'field') {
    if (item.before == null && item.after != null) return '新增字段映射';
    if (item.after == null && item.before != null) return '移除字段映射';
  }
  return changeLabels[item.kind] || item.kind;
}

function displayValue(value) {
  if (value == null) return '—';
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (Array.isArray(value)) return value.length ? value.map(displayValue).join('、') : '空列表';
  if (value === '') return '空字符串';
  if (typeof value !== 'object') return String(value);
  return JSON.stringify(value);
}

function DiffGroup({ item, manual }) {
  const rows = mappingDiffRows(item);
  const details = [item.kind === 'field' && (item.before == null || item.after == null) && changeLabel(item), manual && '人工修改'].filter(Boolean);
  return <tbody>{rows.map((row, index) => <tr key={index}>
    {index === 0 && <td className="diff-object" rowSpan={rows.length}>{item.object}{item.field && <small>{item.field}</small>}</td>}
    <td className="diff-attribute">{row.label || changeLabel(item)}
      {index === 0 && details.length > 0 && <small>{details.join(' · ')}</small>}
    </td>
    <td className="diff-before">{displayValue(row.before)}</td>
    <td className="diff-after">{displayValue(row.after)}</td>
  </tr>)}</tbody>;
}

function DraftObjects({ draft, busy, patch, pendingEdit, setPendingEdit, passed }) {
  const [search, setSearch] = useState('');
  const [overview, setOverview] = useState(false);
  const [focus, setFocus] = useState('');
  const panels = useRef(new Map());
  function locate(name) {
    setOverview(false); setFocus(name);
    requestAnimationFrame(() => {
      const panel = panels.current.get(name);
      const details = panel?.querySelector('details');
      if (details) details.open = true;
      panel?.scrollIntoView({ block: 'start' });
    });
  }
  const problems = draft.checks.trial.problems || [];
  const [pendingOnly, setPendingOnly] = useState(() => draft.issues.length > 0 || problems.length > 0);
  const query = search.trim().toLowerCase();
  const pending = new Set([...draft.issues, ...problems].map((item) => item.object));
  const [order] = useState(() => Object.keys(draft.definitions).sort((first, second) => Number(pending.has(second)) - Number(pending.has(first))));
  const visible = order.filter((name) => {
    const definition = draft.definitions[name];
    if (pendingOnly && !pending.has(name)) return false;
    const object = draft.mapping.objects[name];
    return !query || [name, object?.resource, object?.sources?.[0]?.resource, ...Object.keys(definition.fields), ...Object.values(draft.field_names?.[name] || {}),
      ...Object.values(object?.fields || {}).flatMap((field) => [field.source, field.source_column])]
      .some((value) => typeof value === 'string' && value.toLowerCase().includes(query));
  });
  function stateOf(name) {
    if (draft.definitions[name].source_intent === 'none') return '无需连接';
    if (pending.has(name)) return '待处理';
    const object = draft.mapping.objects[name];
    return object ? `${Object.keys(object.fields).length} 个字段` : '未映射';
  }
  return <>
    <div className="mapping-toolbar">
      <button type="button" disabled={!!pendingEdit} aria-pressed={overview} onClick={() => { setOverview(!overview); setPendingOnly(false); setSearch(''); }}>{overview ? '返回字段映射' : '结构总览'}</button>
      <button type="button" disabled={!!pendingEdit} aria-pressed={pendingOnly} onClick={() => {setPendingOnly(true); setSearch('');}}>待处理（{pending.size} 个对象）</button>
      <button type="button" disabled={!!pendingEdit} aria-pressed={!pendingOnly} onClick={() => {setPendingOnly(false); setSearch('');}}>全部对象（{order.length}）</button>
      <input disabled={!!pendingEdit} type="search" aria-label="搜索对象、资源或字段" placeholder="搜索对象或字段" value={search} onChange={(event) => setSearch(event.target.value)} />
    </div>
    {!visible.length && <p className="mapping-muted">{pendingOnly && !pending.size ? (passed ? '试查已通过，可以发布。' : '字段已全部处理，可以试查。') : '没有符合条件的对象。'}<Button onClick={() => { setSearch(''); setPendingOnly(false); }}>显示全部</Button></p>}
    {!!visible.length && <div className="mapping-layout">
    <nav aria-label="对象清单" className="mapping-outline">{visible.map(name => <button type="button" key={name}
      disabled={!!pendingEdit} aria-current={focus === name} onClick={() => locate(name)}>
      <strong>{name}</strong><small data-warning={pending.has(name)}>{stateOf(name)}</small></button>)}</nav>
    <div className="mapping-panels">{overview ? <table><thead><tr><th>知识包对象</th><th>数据来源</th><th>主键</th><th>映射状态</th></tr></thead>
      <tbody>{visible.map(name => {
        const object = draft.mapping.objects[name];
        return <tr key={name}><td><button className="text-link" type="button" onClick={() => locate(name)}>{name}</button></td>
          <td>{(draft.graph_import ? object?.sources?.[0]?.resource : object?.resource) || '—'}</td>
          <td>{object?.primary_key?.join('、') || '—'}</td><td>{stateOf(name)}</td></tr>;
      })}</tbody></table> : visible.map((name, index) => <div key={name} ref={element => { if (element) panels.current.set(name, element); else panels.current.delete(name); }}>
      <ObjectEditor initiallyOpen={pendingOnly && index === 0} pendingOnly={pendingOnly} definition={draft.definitions[name]}
      busy={busy || (!!pendingEdit && pendingEdit.name !== name)} pending={pendingEdit?.name === name ? pendingEdit.action : ''}
      mark={(action) => setPendingEdit(action ? { name, action } : null)}
      saveOperation={(extension) => patch({ binding_extension: extension })}
      {...{ name, draft, query }} edit={(change) => patch({ edits: [change] })} /></div>)}</div></div>}
  </>;
}

function MappingStructure({ draft, busy, pendingEdit, setPendingEdit, patch }) {
  const [text, setText] = useState(null), [error, setError] = useState('');
  const editing = text !== null;
  const original = JSON.stringify(mappingColumns(draft), null, 2);
  function change(value) {
    setError(''); setText(value);
    setPendingEdit(value === null ? null : { name: '结构编辑', action: 'JSON' });
  }
  async function apply(formatOnly) {
    try {
      const input = JSON.parse(text);
      if (formatOnly) { change(JSON.stringify(input, null, 2)); return; }
      const edits = mappingColumnEdits(draft, input);
      if (!edits.length || await patch({ edits })) change(null);
    } catch (reason) { setError(reason.message); }
  }
  return <details className="mapping-structure" data-pending={editing} onToggle={(event) => {
    if (editing && !event.currentTarget.open) event.currentTarget.open = true;
  }}><summary>Mapping 结构 · {Object.keys(draft.mapping.objects).length} 个对象</summary>
    <p>可直接修改数据源字段名。更换资源或取消映射请使用下方字段表。</p>
    {error && <Alert tone="red">{error}</Alert>}
    {editing ? <><textarea aria-label="编辑字段 JSON" rows={14} value={text} disabled={busy} onChange={(event) => change(event.target.value)} />
      <div className="actions"><Button disabled={busy} onClick={() => apply(true)}>格式化</Button>
        <Button disabled={busy} onClick={() => change(null)}>取消编辑</Button>
        <Button data-draft-save disabled={busy} variant="primary" onClick={() => apply(false)}>应用到草稿</Button></div></> : <>
      <Button disabled={busy || !!pendingEdit || original === '{}'} onClick={() => change(original)}>编辑字段 JSON</Button>
      <pre>{original}</pre></>}
    <details><summary>完整 Mapping（只读）</summary><pre>{JSON.stringify(draft.mapping, null, 2)}</pre></details>
  </details>;
}

export function MappingEditor({ source, onClose, initial, temporary, family, versions: versionsFirst, navigate, onEditVersion, registerDirty }) {
  const canEvaluate = !isSearchSource(source);
  const [packages, setPackages] = useState([]), [releases, setReleases] = useState([]);
  const ontology = family.ontology_id;
  const [draft, setDraft] = useState(initial);
  const release = draft?.package_ref.release_id;
  const [history, setHistory] = useState([]), [versions, setVersions] = useState([]);
  const [left, setLeft] = useState(''), [diff, setDiff] = useState(null);
  const [action, setAction] = useState(null), [value, setValue] = useState('');
  const [expired, setExpired] = useState(false);
  const [tab, setTab] = useState(versionsFirst ? 'versions' : 'edit'), [error, setError] = useState(''), [busy, setBusy] = useState(false);
  const record = `/mapping-drafts/${draft?.id}`;
  const [savedRevision, setSavedRevision] = useState(null);
  const [saveFeedback, setSaveFeedback] = useState(0);
  useEffect(() => {
    if (!saveFeedback) return;
    const timeout = setTimeout(() => setSaveFeedback(0), 2200);
    return () => clearTimeout(timeout);
  }, [saveFeedback]);
  const [discarding, setDiscarding] = useState(false);
  const [pendingEdit, setPendingEdit] = useState(null);
  const dirtyRef = useRef(registerDirty);
  dirtyRef.current = registerDirty;
  useEffect(() => {
    dirtyRef.current(!!pendingEdit);
    return () => dirtyRef.current(false);
  }, [pendingEdit]);
  const [undo, setUndo] = useState([]), [redo, setRedo] = useState([]);
  useEffect(() => { setUndo([]); setRedo([]); }, [record]);
  function patch(change, direction) {
    return run(async () => {
      const reverse = change.edits ? { edits: change.edits.map(({ object, field }) =>
        draft.effective_edits.find((edit) => edit.object === object && edit.field === field) || { op: 'reset_field', object, field }) }
        : { binding_extension: draft.binding_extension || null };
      const updated = await api(record, { revision: draft.revision, ...change }, 'PATCH');
      setUndo(direction === 'undo' ? undo.slice(0, -1) : [...undo.slice(-29), reverse]);
      setRedo(direction === 'undo' ? [...redo, reverse] : direction === 'redo' ? redo.slice(0, -1) : []);
      setDraft(updated); setPendingEdit(null);
    });
  }
  const [published, setPublished] = useState(null);
  const feedback = useRef(null);
  const editor = useRef(null);
  const locked = busy || !!pendingEdit;
  useEffect(() => {
    if (error || diff || published) feedback.current?.scrollIntoView({ block: 'start' });
  }, [error, diff, published]);
  useEffect(() => {
    const body = editor.current?.closest('.dialog-body');
    if (body) body.scrollTop = 0;
  }, [tab]);
  useEffect(() => {
    if (!pendingEdit) return;
    const warn = (event) => { event.preventDefault(); event.returnValue = ''; };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [pendingEdit]);
  function locateEdit() {
    const panel = editor.current?.querySelector('[data-pending="true"]');
    if (panel) {
      panel.open = true;
      panel.querySelector('input:not(:disabled), select:not(:disabled), button:not(:disabled)')?.scrollIntoView({ block: 'center' });
    }
  }
  function savePending() {
    if (!pendingEdit) {
      return run(async () => {
        const current = await api(record);
        if (current.revision !== draft.revision) throw new Error('草稿已更新，请关闭后重新打开。');
        setSavedRevision(current.revision);
        setSaveFeedback(Date.now());
      });
    }
    const save = editor.current?.querySelector('[data-pending="true"] [data-draft-save]');
    if (!save || save.disabled) { locateEdit(); setError('请补全当前编辑项后再保存。'); return; }
    save.click();
  }
  const trial = draft?.checks.trial;
  const untouched = temporary && savedRevision !== draft?.revision && draft?.revision === 1 && trial?.state === 'pending' && !trial.check_id;
  async function close() {
    if (busy) return;
    if (pendingEdit) { locateEdit(); setError('有未保存的修改，请先保存草稿或取消当前修改。'); return; }
    if (untouched && !await run(() => api(`${record}?revision=1`, undefined, 'DELETE'))) return;
    onClose();
  }
  useEffect(() => setDiscarding(false), [record, draft?.revision, tab]);
  const [pollFailed, setPollFailed] = useState(false);
  useEffect(() => {
    setExpired(false);
    if (trial?.state !== 'passed') return;
    const remaining = trialDeadline(trial) - Date.now();
    if (remaining <= 0) { setExpired(true); return; }
    const timer = setTimeout(() => setExpired(true), remaining);
    return () => clearTimeout(timer);
  }, [trial]);
  const passed = trial?.state === 'passed' && !expired && trialDeadline(trial) > Date.now();
  const checking = !!draftProgress(trial).polling;
  useEffect(() => {
    if (!checking) { setPollFailed(false); return; }
    if (pollFailed) return;
    let live = true, timer;
    async function poll() {
      try {
        const updated = await api(record);
        if (!live) return;
        if (draftProgress(updated.checks.trial).polling && updated.checks.trial.check_id === trial.check_id) timer = setTimeout(poll, 1200);
        else setDraft(updated);
      } catch (reason) { if (live) { setPollFailed(true); setError(reason.message); } }
    }
    timer = setTimeout(poll, 600);
    return () => { live = false; clearTimeout(timer); };
  }, [checking, record, trial?.check_id, pollFailed]);
  const supported = (source.mode === 'dataset' && source.provider !== 'neo4j') || (source.mode === 'connection' && ['neo4j', 'nl2sql_http', 'nl2sql_template'].includes(source.provider)) ||
    (source.target?.mapping_modes?.length && source.target.discovery !== 'unavailable');
  useEffect(() => {
    let live = true;
    Promise.all([allPages('/packages'), allPages('/mapping-drafts')]).then(([items, drafts]) => {
      if (!live) return;
      setPackages(items);
      setHistory(drafts.filter((row) => row.family_id === family.id));
    }).catch((reason) => live && setError(reason.message));
    return () => { live = false; };
    }, [source.id, family.id]);
  useEffect(() => { if (versionsFirst) run(showVersions); }, [versionsFirst]);
  useEffect(() => {
    if (!ontology) return;
    let live = true;
    allPages(`/packages/${encodeURIComponent(ontology)}/releases`).then((rows) => {
      if (!live) return;
      const formal = rows.filter((row) => row.kind === 'release');
      setReleases(formal);
    }).catch((reason) => live && setError(reason.message));
    return () => { live = false; };
  }, [ontology]);
  async function run(action) {
    setBusy(true);
    setError('');
    try { await action(); return true; } catch (reason) { setError(reason.message); return false; } finally { setBusy(false); }
  }
  async function showVersions() {
    const [rows, drafts] = await Promise.all([allPages(`/mappings?ontology_id=${encodeURIComponent(ontology)}`), allPages('/mapping-drafts')]);
    setVersions(rows.filter((item) => item.family_id === family.id));
    setHistory(drafts.filter((item) => item.family_id === family.id));
    setAction(null); setValue('');
    setDiff(null); setLeft('');
    setTab('versions');
  }
  function chooseVerification(row) {
    setValue('');
    setAction(null);
    run(async () => {
      const tasks = await allPages(`/runs?run_type=data&ontology_id=${encodeURIComponent(ontology)}`);
      setAction({ row, op: 'verify', tasks: mappingVerificationRuns(tasks, row, source) });
    });
  }
  function compare(right) {
    setError(''); setDiff(null);
    if (!left || left === right) { setDiff(null); setLeft(left ? '' : right); return; }
    const query = new URLSearchParams({ ontology_id: ontology, left, right });
    run(async () => setDiff(await api(`/mappings/diff?${query}`)));
  }
  const comparisonLabel = (key) => !left ? '作为对比基准' : left === key ? '取消基准' : '与基准对比';
  const side = (item) => item.draft_id ? `草稿 · 修订 ${item.revision}` : item.version_label || `M${item.seq}`;
  function publish() {
    run(async () => {
      const intent = requestId('mapping', `${draft.id}:${draft.revision}`);
      const result = await api(`${record}/publications`, { revision: draft.revision, request_id: intent.id,
        check_id: trial.check_id, effective_digest: draft.effective_digest || draft.content_digest });
      intent.done(); setDraft(null); setHistory([]); setTab('versions');
      setPublished(result.version_label || `M${result.seq}`);
      await showVersions();
    });
  }
  const releaseLabel = (id) => releases.find((item) => item.release_id === id)?.version || '历史版本';
  const failure = { trial_input_required: '请联系接口管理员为只读操作配置必填参数的试查值。',
    dependency_unavailable: '依赖服务暂不可用，请稍后重试。', partial_schema: '数据源结构不完整，请核对资源和字段。',
    schema_invalid: '存在重复的表名或字段名，请核对数据源结构。', capability_missing: '当前来源不支持读取结构，请检查数据源类型和配置。',
    graph_scope_required: '请在「配置 → 数据源」补全图导入隔离字段。',
    isolated_graph_required: '上次试查未完成，请重新试查。',
    graph_scope_forbidden: '无权使用当前图数据范围，请检查数据源的隔离配置。',
    graph_empty: '当前范围未匹配图数据，请核对隔离字段和值。', schema_required: '未读取到可用结构，请检查数据源和隔离范围。',
    graph_check_unavailable: '无法读取图库，请检查连接和访问权限后重试。',
    schema_mismatch: '请核对下方字段后重试。', target_changed: '数据源已变化，请刷新后重新生成。' };
  const trialText = pollFailed ? '暂时无法获取试查结果' : checking ? '正在试查…' : expired ? '试查已过期，请重新试查' : passed ? '试查通过，10 分钟内可发布'
    : trial?.state === 'cancelled' ? '已取消试查' : trial?.state === 'failed' ? `试查失败：${trial.message || failure[trial.code] || '请检查连接和字段后重试。'}`
    : draft?.issues.length ? '请补全下方匹配，再试查' : '字段已配置，待试查';
  const trialProblem = pendingEdit ? '请先保存草稿，再试查。' : draft?.issues.length ? '请先处理待匹配字段，再试查。'
    : draft && !Object.keys(draft.mapping.objects).length ? '请先配置至少一个映射对象。' : '';
  const blocked = trialProblem || (checking ? '正在试查，请稍候' : expired ? '试查已过期，请重新试查' : !passed ? '请先通过试查' : '');
  function startTrial() {
    if (trialProblem) { setError(trialProblem); return; }
    run(async () => {
      await api(`${record}/checks`, { revision: draft.revision });
      setDraft(await api(record));
    });
  }
  return <Modal drawer title={`${family.name} · ${tab === 'versions' ? '版本记录' : '编辑草稿'}`} onClose={close} footer={<>
    {draft && tab === 'edit' && <>
      <div className="draft-status" role="status">{pendingEdit ? <button type="button" className="text-link" onClick={locateEdit}>
        {pendingEdit.name} · 尚未保存</button> : untouched ? '尚未修改' : <>{savedRevision === draft.revision ? '当前草稿已保存' : '草稿已保存'} {draft.saved_at && new Date(draft.saved_at * 1000).toLocaleString('zh-CN', { hour12: false })}</>}</div>
      {!discarding ? <Button variant="text" disabled={locked || checking} onClick={() => setDiscarding(true)}>放弃修改</Button> : <>
        <Button disabled={busy} onClick={() => setDiscarding(false)}>保留草稿</Button>
        <Button disabled={locked || checking} onClick={() => run(async () => {
          await api(`${record}?revision=${draft.revision}`, undefined, 'DELETE');
          onClose();
        })}>确认放弃未发布修改</Button>
      </>}
    </>}
    <Button disabled={busy} onClick={close}>关闭</Button>
    {draft && tab === 'edit' && <>
      {saveFeedback > 0 && !pendingEdit && <span role="status">已保存，无待提交修改</span>}
      <Button variant="primary" disabled={busy || checking} title="仅保存草稿，不发布新版本" onClick={savePending}>保存草稿</Button>
      {checking && <Button disabled={busy} onClick={() => run(async () => {
        await api(`${record}/checks/${trial.check_id}/cancel`, { revision: draft.revision, request_id: trial.check_id });
        setDraft(await api(record));
      })}>取消试查</Button>}
      <Button variant="primary" disabled={busy || checking} onClick={startTrial}>{checking ? '试查中…' : passed && !pendingEdit ? '重新试查' : '试查'}</Button>
      <span className="mapping-publish" title={blocked || '发布新版本，不自动切换消费端选用'} tabIndex={blocked ? 0 : undefined}>
        <Button variant={blocked ? '' : 'primary'} aria-description={blocked} disabled={busy || !!blocked} onClick={publish}>发布</Button>
      </span>
    </>}
  </>}>
    <div className="mapping-editor" ref={editor}>
    {error && <div ref={feedback}><Alert tone="red">{error}</Alert></div>}
    {pollFailed && <Button disabled={busy} onClick={() => { setError(''); setPollFailed(false); }}>重新获取试查结果</Button>}
    <div className="mapping-intro">
      <span>知识包<strong>{packages.find((item) => item.ontology_id === ontology)?.name || '加载中'}</strong>{release && <small>{releaseLabel(release)}</small>}</span>
      <span>参考数据源<strong>{source.name}</strong></span>
    </div>
    {draft && tab === 'edit' && <ScopeSummary source={source} ontologyId={ontology} />}
    <div className="mapping-edit-bar">
    {draft && <Segmented value={tab} items={[[ 'edit', '编辑草稿' ], [ 'versions', '版本与对比' ]]}
      label="Mapping 配置视图" onChange={(value) => {
        if (pendingEdit) { locateEdit(); setError('请先保存草稿或取消当前修改，再查看版本。'); return; }
        if (busy || tab === value) return;
        setPublished(null); setDiff(null);
        if (value === 'edit') setTab(value); else run(showVersions);
      }} />}
    {draft && tab === 'edit' && <div className="actions">
      <Button disabled={locked || checking || !undo.length} onClick={() => patch(undo.at(-1), 'undo')}>撤销</Button>
      <Button disabled={locked || checking || !redo.length} onClick={() => patch(redo.at(-1), 'redo')}>重做</Button>
    </div>}
    </div>
    {published && <div ref={!error && !diff ? feedback : null} className="mapping-published" role="status">
      <strong>{published} 已发布</strong>请到消费工作台「Mapping 管理」试查并确认选用。当前工作空间不会自动切换。
    </div>}
    {tab === 'versions' ? <>
      <p className="mapping-muted">{left ? '已选对比基准，请选择另一个草稿或版本。' : '先选择对比基准，再与另一份草稿或版本对比。'}
        <Help>草稿试查通过后待发布，发布成功才分配版本号。评测已验证表示完整评测证据已通过核对。已撤回的版本不能再选用。</Help></p>
      {diff && <section ref={!error ? feedback : null} className="mapping-diff" aria-live="polite">
        <strong>{side(diff.left)} → {side(diff.right)} · {diff.total ?? diff.changes.length} 项差异</strong>
        {diff.truncated && <p>仅展示前 500 项</p>}
        {diff.edits_changed && <p>人工指定的内容已变化</p>}
        {diff.definition_changed && <p>业务定义已变化</p>}
        {diff.base_changed && <p>两个版本基于不同的知识包版本</p>}
        {!diff.changes.length ? <p>两个版本的 Mapping 内容一致。</p> : <table>
          <thead><tr><th>对象 / 字段</th><th>变更</th><th>原值</th><th>新值</th></tr></thead>
          {diff.changes.map((item, index) => <DiffGroup key={index} item={item}
            manual={diff.reasons?.some(reason => reason.object === item.object && reason.field === item.field && reason.reason === 'manual_edit')} />)}
        </table>}
      </section>}
      {history.filter((item) => item.package_ref.ontology_id === ontology).map((item) => {
        const key = `draft:${item.id}:${item.revision}`;
        const current = draft?.id === item.id ? draft : item;
        const parent = versions.find((row) => row.mapping_id === current.parent_mapping_id);
        return <div className="mapping-version mapping-draft-row" key={key} data-base={left === key}><span>{unchangedCopy(current, parent, source) ? `编辑副本 · 与 ${parent.version_label} 相同` : <DraftProgress item={current} source={source} />} · 知识包 {releaseLabel(item.package_ref.release_id)} · 修订 {current.revision}</span>
          {source.revision !== item.data_source_revision ? ' · 数据源已更新，请重新生成' : <>
            {canEvaluate && <DraftRun item={current} navigate={navigate} busy={busy} />}
            <Button disabled={busy} onClick={() => compare(key)}>{comparisonLabel(key)}</Button></>}</div>;
      })}
      {!versions.length && !busy && <p>暂无正式版本。草稿试查通过后即可发布。</p>}
      {!!history.length && !!versions.length && <p className="mapping-muted">每份 Mapping 同时只能编辑一份草稿。若要更换起始版本，请先结束当前编辑。</p>}
      {versions.map((row) => <section key={row.mapping_id} className="mapping-version" data-base={left === row.mapping_id}>
        <strong>{side(row)} · {publicationLabel(row)}</strong>
        <p>基于知识包 {releaseLabel(row.base_release_id)} · {({ api: '接口字段', graph: '图数据', sql: '数据表' })[row.mode] || row.mode} · 发布于 {new Date(row.created_at).toLocaleString('zh-CN', { hour12: false })} {row.note}</p>
        {row.status !== 'withdrawn' && <>
          {canEvaluate && <Button disabled={busy} onClick={() => navigate(`/new?${new URLSearchParams({ ontology_id: ontology, release_id: row.base_release_id, mapping_id: row.mapping_id })}`)}>发起评测</Button>}
          {!history.length && <Button disabled={busy} onClick={() => onEditVersion(row)}>基于此版本编辑</Button>}
          {canEvaluate && <Button disabled={busy} onClick={() => chooseVerification(row)}>申请验证</Button>}
          <Button variant="mapping-withdraw" disabled={busy} onClick={() => { setValue(''); setAction({ row, op: 'withdraw' }); }}>撤回版本</Button>
        </>}
        <Button disabled={busy} onClick={() => compare(row.mapping_id)}>{comparisonLabel(row.mapping_id)}</Button>
        {action?.row.mapping_id === row.mapping_id && <section className="mapping-action">
          {action.op === 'verify' ? <Field label="选择评测任务" hint={action.tasks.length
            ? '仅列出全部通过的匹配任务。提交后还会核对每个对象的实际读取记录。'
            : `暂无匹配任务。请使用知识包 ${releaseLabel(row.base_release_id)} 和 ${side(row)} 完成评测，确保每个对象都有实际查询结果。`}>
            <select disabled={busy || !action.tasks.length} value={value} onChange={(event) => setValue(event.target.value)}>
              <option value="">{action.tasks.length ? '请选择已通过的任务' : '暂无匹配任务'}</option>
              {action.tasks.map((task) => {
                const time = runStartTime(task);
                return <option value={task.id} key={task.id}>
                  {time && `${time.date} ${time.time} · `}{task.eval_set_name || '评测集快照'} · {task.case_count} 题
                </option>;
              })}
            </select>
          </Field> : <Field label="撤回原因" hint="撤回后无法恢复，已选用空间将暂停依赖此版本的查询。">
            <input disabled={busy} value={value} maxLength={500} onKeyDown={event => { if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); } }} onChange={(event) => setValue(event.target.value)} />
          </Field>}
          <Button disabled={busy} onClick={() => setAction(null)}>取消</Button>
          <Button disabled={busy || !value.trim()} onClick={() => run(async () => {
            await api(`/mappings/${row.mapping_id}/${action.op}`, action.op === 'verify' ? { run_id: value.trim() }
              : { ontology_id: ontology, revision: row.revision, note: value.trim() });
            setPublished(null); await showVersions();
          })}>{action.op === 'verify' ? '提交验证' : '确认撤回'}</Button>
        </section>}
      </section>)}
    </> : !supported ? <Alert>{source.target?.mapping_requirement === 'not_applicable' ? '原生问答无需映射。' : '当前来源尚无可用的结构发现适配器。'}</Alert> : ontology && <>
      {draft && <>
        <MappingStructure key={draft.id} busy={busy || checking} {...{ draft, pendingEdit, setPendingEdit, patch }} />
        {draft.skipped_names?.length > 0 && <Alert tone="amber">已跳过不支持的图库名称（最多显示 10 个）：{draft.skipped_names.join('、')}</Alert>}
        <div className="mapping-progress" role="status" data-passed={passed && !pendingEdit} data-failed={trial.state === 'failed' && !pendingEdit}>
          <strong>{pendingEdit ? '有未保存的修改' : trialText}</strong>
          <Help>草稿仅在评测侧可见。发布后才分配版本号并供消费端选用。</Help>
        </div>
        {trial.problems?.map((item, index) => <Alert key={index} tone="red" title={`${item.object}.${item.field} → ${item.table}.${item.column}`}>
          {item.kind === 'table_missing' ? '数据源中未找到该资源' : item.kind === 'type_mismatch' ? issueLabels.type_mismatch
            : draft.mode === 'api' ? '网关未提供该字段，请核对字段名或接口配置' : '数据源中未找到该字段'}</Alert>)}
        {source.mode === 'dataset' && <Alert>只读试查将使用独立临时库，结束后自动清理。</Alert>}
        {draft.issues.filter((item) => item.code === 'unresolved_edit' || !draft.definitions[item.object]).map((item, index) => <Alert key={index} tone="amber"
          title={[item.object, ...item.fields || []].filter(Boolean).join('.')} action={item.code === 'unresolved_edit' &&
            <Button disabled={locked || checking} onClick={() => patch({ edits: [{ op: 'reset_field', object: item.object, field: item.fields[0] }] })}>还原</Button>}>
          {issueLabels[item.code]}
        </Alert>)}
        <DraftObjects key={trial.problems?.length ? trial.check_id : draft.id} draft={draft} busy={busy || checking} {...{ pendingEdit, setPendingEdit, patch, passed }} />
      </>}
    </>}
    </div>
  </Modal>;
}
