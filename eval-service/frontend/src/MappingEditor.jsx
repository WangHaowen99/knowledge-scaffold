import { useEffect, useState } from 'react';
import { allPages, api, requestId } from './api.js';
import { Alert, Button, Field, Modal, Segmented } from './ui.jsx';

const issueLabels = {
  primary_key_required: '缺少可靠主键，请在建模侧补充后重新发布',
  ambiguous_resource: '多个表同分，请手动指定列',
  unmatched_resource: '未匹配到唯一的表，请指定主键及目标列',
  unmatched_fields: '未匹配字段',
  unresolved_edit: '历史绑定已失效，请重新指定或还原',
  duplicate_column: '多个字段指向同一列，请调整绑定',
  resource_conflict: '手工指定的列不属于同一资源，请还原或重新指定',
  type_mismatch: '业务类型与目标字段类型不兼容',
};

function OperationBinding({ draft, name, busy, save }) {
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
    <Field label="Catalog 只读操作" hint="多个操作能返回相同字段时，请指定一个操作。">
      <select value={operationId} disabled={busy} onChange={(event) => { setOperationId(event.target.value); setParameters({}); }}>
        <option value="">自动匹配唯一操作</option>
        {operations.map((item) => <option value={item.id} key={item.id}>{item.id} · {item.items_path}</option>)}
      </select>
    </Field>
    {operation?.parameters.map((key) => <Field key={key} label={`输入参数 ${key}`}>
      <select value={parameters[key]?.field || ''} disabled={busy} onChange={(event) => {
        const values = { ...parameters };
        if (event.target.value) values[key] = { field: event.target.value }; else delete values[key];
        setParameters(values);
      }}><option value="">未指定</option>{Object.keys(object.fields).map((field) => <option key={field}>{field}</option>)}</select>
    </Field>)}
    {operation && !complete && <p>请绑定一组必填参数：{operation.required.map((group) => group.join('、')).join(' 或 ')}</p>}
    <Button disabled={busy || (!!operationId && !complete)} onClick={submit}>保存操作绑定</Button>
  </section>;
}

function ObjectEditor({ draft, name, definition, edit, busy, saveOperation }) {
  const mapped = draft.mapping.objects[name];
  const [selected, select] = useState('');
  const [excluding, setExcluding] = useState(null);
  const [reason, setReason] = useState('');
  const edits = draft.effective_edits.filter((item) => item.object === name);
  const resource = edits.find((item) => item.field === '');
  const mappedTable = draft.graph_import ? mapped?.sources[0]?.resource : mapped?.resource;
  const table = selected || resource?.table || mappedTable || '';
  const protectedFields = draft.protected_fields?.[name];
  function restore() {
    select('');
    edit({ op: 'reset_field', object: name, field: '' });
  }
  if (definition.source_intent === 'none') return <p>{name} · 无数据来源</p>;
  if (resource?.op === 'exclude_object') return <p>{name} · 已排除：{resource.reason} <Button disabled={busy} onClick={restore}>还原对象</Button></p>;
  return <details open className="panel">
    <summary><strong>{name}</strong> · {mapped?.resource || '待匹配'}</summary>
    <Field label="目标资源" hint="固定选择可保留同名匹配；换资源后需重新核对手动绑定。">
      <select disabled={busy} value={table} onChange={(event) => select(event.target.value)}>
        <option value="">请选择</option>
        {Object.keys(draft.tables).map((key) => <option key={key}>{key}</option>)}
      </select>
    </Field>
    <Button disabled={busy || !table || resource?.table === table} onClick={() => edit({ op: 'set_resource', object: name, field: '', table })}>固定资源</Button>
    {resource && <Button disabled={busy} onClick={restore}>还原资源</Button>}
    {!protectedFields && !edits.length && <Button disabled={busy} onClick={() => setExcluding('')}>排除对象</Button>}
    {excluding !== null && <section>
      <Field label={`排除 ${name}${excluding ? `.${excluding}` : ''} 的理由`}>
        <input value={reason} maxLength={300} onChange={(event) => setReason(event.target.value)} />
      </Field>
      <Button disabled={busy || !reason.trim()} onClick={() => {
        edit({ op: excluding ? 'exclude_field' : 'exclude_object', object: name, field: excluding, reason: reason.trim() });
        setExcluding(null); setReason('');
      }}>确认排除</Button>
      <Button disabled={busy} onClick={() => { setExcluding(null); setReason(''); }}>取消</Button>
    </section>}
    <table><thead><tr><th>业务字段</th><th>目标列</th><th>操作</th></tr></thead><tbody>
      {Object.entries(definition.fields).filter(([, field]) => field.stored).map(([field]) => {
        const primary = definition.primary_key.includes(field);
        const override = edits.find((item) => item.field === field);
        const rule = mapped?.fields[field];
        const column = override?.table === table ? override.column : mappedTable === table ? rule?.source_column || rule?.source : '';
        const change = (op, args) => edit({ op, object: name, field, ...args });
        return <tr key={field}><td>{field}{primary && ' · 主键'}</td><td>
          <select aria-label={`${name}.${field}`} disabled={!table || busy} value={column || ''}
            onChange={(event) => change('set_column', { table, column: event.target.value })}>
            <option value="" disabled>{override?.op === 'exclude_field' ? '已排除' : '待匹配'}</option>
            {draft.tables[table]?.map((key) => <option key={key}>{key}</option>)}
          </select>
        </td><td>{override ? <>{override.reason || '人工指定'} <Button disabled={busy} onClick={() => change('reset_field')}>还原</Button></>
          : protectedFields?.includes(field) ? '关系字段' : !primary && <Button disabled={busy} onClick={() => setExcluding(field)}>排除</Button>}</td></tr>;
      })}
    </tbody></table>
    {mapped && draft.mode === 'api' && <OperationBinding key={`${name}:${draft.revision}`} {...{ draft, name, busy }} save={saveOperation} />}
  </details>;
}

function ToolEvaluation({ draft, source, onRun, run, busy }) {
  const [sets, setSets] = useState([]), [chosen, setChosen] = useState('');
  const [name, setName] = useState(''), [loadError, setLoadError] = useState('');
  const [text, setText] = useState(() => {
    const [entity, object] = Object.entries(draft.mapping.objects)[0];
    return JSON.stringify([{ case_id: 'case_1', tool: 'property_filter', arguments: { queries: [{
      element_class: entity, element_type: 'NODE', query_id: 'q1', filter_dict: {},
      return_properties: Object.keys(object.fields), limit: 10,
    }] }, assertions: { row_count: 1, mapping_used: true } }], null, 2);
  });
  useEffect(() => {
    let live = true;
    allPages('/eval-sets').then((rows) => {
      if (live) setSets(rows.filter((row) => row.execution_kind === 'mcp'));
    }).catch((reason) => live && setLoadError(reason.message));
    return () => { live = false; };
  }, []);
  async function save() {
    const cases = JSON.parse(text);
    const row = await api('/eval-sets', { name: name.trim(), execution_kind: 'mcp', cases });
    setSets([row, ...sets]); setChosen(row.id);
  }
  async function start() {
    const selected = sets.find((item) => item.id === chosen);
    const intent = requestId('mcp-prepare', `${draft.id}:${draft.revision}`);
    const preparation = await api('/package-preparations', { request_id: intent.id, package_ref: draft.package_ref,
      execution_kind: 'mcp', draft_id: draft.id, draft_revision: draft.revision, data_source_id: source.id });
    const key = requestId('mcp-run', `${preparation.id}:${selected.id}:${selected.revision}`);
    const result = await api('/runs', { request_id: key.id, preparation_id: preparation.id,
      eval_set_id: selected.id, eval_set_revision: selected.revision });
    key.done(); intent.done(); onRun(result.id);
  }
  return <details className="panel"><summary>用当前草稿运行 MCP 评测</summary>
    <p>固定本次映射，执行只读工具并按断言判分，不改变工作空间日常选择。</p>
    {loadError && <Alert tone="red">{loadError}</Alert>}
    <Field label="工具评测集"><select disabled={busy} value={chosen} onChange={(event) => setChosen(event.target.value)}>
      <option value="">新建工具评测集</option>
      {sets.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.case_count} 条</option>)}
    </select></Field>
    {!chosen ? <>
      <Field label="评测集名称"><input value={name} onChange={(event) => setName(event.target.value)} /></Field>
      <Field label="工具用例 JSON" hint="可断言 rows、row_count 或 result；无序行可指定 unordered_by 业务键。预期业务错误单独使用 error_code。">
        <textarea rows={14} value={text} onChange={(event) => setText(event.target.value)} />
      </Field>
      <Button disabled={busy || !name.trim()} onClick={() => run(save)}>保存工具评测集</Button>
    </> : <Button disabled={busy} onClick={() => run(start)}>开始 MCP 评测</Button>}
  </details>;
}

export function MappingEditor({ source, onClose, onRun }) {
  const [packages, setPackages] = useState([]), [releases, setReleases] = useState([]);
  const [ontology, setOntology] = useState(source.workspace_ref?.ontology_id || '');
  const [release, setRelease] = useState(''), [draft, setDraft] = useState(null);
  const [history, setHistory] = useState([]), [versions, setVersions] = useState([]);
  const [parent, setParent] = useState(''), [left, setLeft] = useState(''), [diff, setDiff] = useState(null);
  const [action, setAction] = useState(null), [value, setValue] = useState('');
  const [parameters, setParameters] = useState('{}');
  const [manual, setManual] = useState('');
  const [tab, setTab] = useState('edit'), [error, setError] = useState(''), [busy, setBusy] = useState(false);
  const record = `/mapping-drafts/${draft?.id}`;
  const [confirmGraph, setConfirmGraph] = useState(false);
  const [discarding, setDiscarding] = useState(false);
  useEffect(() => setDiscarding(false), [record, draft?.revision, tab]);
  useEffect(() => { setParameters('{}'); setConfirmGraph(false); }, [record, draft?.revision]);
  const trial = draft?.checks.trial;
  const checking = trial?.state === 'pending' && !!trial.check_id;
  useEffect(() => {
    if (!checking) return;
    let live = true, timer;
    async function poll() {
      try {
        const updated = await api(record);
        if (!live) return;
        if (updated.checks.trial.state === 'pending' && updated.checks.trial.check_id === trial.check_id) timer = setTimeout(poll, 1200);
        else setDraft(updated);
      } catch (reason) { if (live) setError(reason.message); }
    }
    timer = setTimeout(poll, 600);
    return () => { live = false; clearTimeout(timer); };
  }, [checking, record, trial?.check_id]);
  const supported = (source.mode === 'dataset' && source.provider !== 'neo4j') || (source.mode === 'connection' && ['neo4j', 'nl2sql_http', 'nl2sql_template'].includes(source.provider)) ||
    (source.mode === 'workspace' && source.target?.mapping_modes?.length && source.target.discovery !== 'unavailable');
  useEffect(() => {
    let live = true;
    Promise.all([allPages('/packages'), allPages('/mapping-drafts')]).then(([items, drafts]) => {
      if (!live) return;
      setPackages(items);
      setHistory(drafts.filter((row) => row.data_source_id === source.id));
    }).catch((reason) => live && setError(reason.message));
    return () => { live = false; };
  }, [source.id]);
  useEffect(() => {
    if (!ontology) return;
    let live = true;
    allPages(`/packages/${encodeURIComponent(ontology)}/releases`).then((rows) => {
      if (live) setReleases(rows.filter((row) => row.kind === 'release'));
    }).catch((reason) => live && setError(reason.message));
    return () => { live = false; };
  }, [ontology]);
  async function run(action) {
    setBusy(true);
    setError('');
    try { await action(); } catch (reason) { setError(reason.message); } finally { setBusy(false); }
  }
  async function showVersions() {
    const [rows, drafts] = await Promise.all([allPages(`/mappings?ontology_id=${encodeURIComponent(ontology)}`), allPages('/mapping-drafts')]);
    setVersions(rows);
    setHistory(drafts.filter((item) => item.data_source_id === source.id));
    setAction(null); setValue('');
    setDiff(null); setLeft('');
    setTab('versions');
  }
  function compare(right) {
    if (!left || left === right) { setDiff(null); setLeft(left ? '' : right); return; }
    const query = new URLSearchParams({ ontology_id: ontology, left, right });
    run(async () => setDiff(await api(`/mappings/diff?${query}`)));
  }
  const comparisonLabel = (key) => !left ? '作为对比基准' : left === key ? '取消基准' : '与基准对比';
  const side = (item) => item.draft_id ? `草稿 ${item.draft_id.slice(-8)} · 修订 ${item.revision}` : `M${item.seq}`;
  function create() {
    const kind = source.mode === 'dataset' ? 'upload' : source.mode;
    run(async () => {
      const row = await api('/mapping-drafts', { package_ref: { ontology_id: ontology, release_id: release },
        parent_mapping_id: parent || undefined,
        schema_source: { kind, data_source_id: source.id, workspace_ref: source.workspace_ref,
          ...(manual.trim() ? { tables: JSON.parse(manual) } : {}) } });
      setHistory([row, ...history.filter((item) => item.id !== row.id)]);
      setDraft(row);
    });
  }
  function publish() {
    run(async () => {
      const intent = requestId('mapping', `${draft.id}:${draft.revision}`);
      await api(`${record}/publications`, { revision: draft.revision, request_id: intent.id,
        check_id: trial.check_id, effective_digest: draft.effective_digest || draft.content_digest });
      await showVersions();
    });
  }
  return <Modal drawer title={`管理映射 · ${source.name}`} onClose={onClose} footer={<>
    <Button onClick={onClose}>关闭</Button>
    {draft && tab === 'edit' && <>
      {!discarding ? <Button disabled={busy || checking} onClick={() => setDiscarding(true)}>放弃草稿</Button> : <>
        <Button disabled={busy} onClick={() => setDiscarding(false)}>保留草稿</Button>
        <Button disabled={busy || checking} onClick={() => run(async () => {
          await api(`${record}?revision=${draft.revision}`, undefined, 'DELETE');
          setHistory(history.filter((item) => item.id !== draft.id));
          setDraft(null);
        })}>确认放弃未发布修改</Button>
      </>}
      {checking && <Button disabled={busy} onClick={() => run(async () => {
        await api(`${record}/checks/${trial.check_id}/cancel`, { revision: draft.revision, request_id: trial.check_id });
        setDraft(await api(record));
      })}>取消试查</Button>}
      <Button disabled={busy || checking || !!draft.issues.length || !Object.keys(draft.mapping.objects).length || (draft.graph_import && !confirmGraph)}
        onClick={() => run(async () => {
          const params = draft.mode === 'api' ? JSON.parse(parameters) : undefined;
          setParameters('{}');
          await api(`${record}/checks`, { revision: draft.revision, trial_parameters: params, confirm_isolated_graph: confirmGraph });
          setDraft(await api(record));
        })}>{draft.graph_import ? '隔离试查' : '只读试查'}</Button>
      <Button variant="primary" disabled={busy || trial.state !== 'passed'} onClick={publish}>发布独立版本</Button>
    </>}
  </>}>
    <p>独立映射在此生成和发布。试查通过即可发布「已试查」版本，无需创建评测集或启动评测任务。发布后，请在消费工作空间试查并确认选用。</p>
    {error && <Alert tone="red">{error}</Alert>}
    <Field label="知识包"><select disabled={busy || !!source.workspace_ref} value={ontology} onChange={(event) => {
      setOntology(event.target.value); setDraft(null); setRelease(''); setReleases([]); setTab('edit'); setError(''); setParent('');
    }}><option value="">请选择知识包</option>
      {packages.map((item) => <option key={item.ontology_id} value={item.ontology_id}>{item.name || item.ontology_id}</option>)}
    </select></Field>
    {ontology && <Segmented value={tab} items={[[ 'edit', '编辑草稿' ], [ 'versions', '已发布版本' ]]}
      onChange={(value) => !busy && (value === 'edit' ? setTab(value) : run(showVersions))} />}
    {tab === 'versions' ? <>
      {history.filter((item) => item.package_ref.ontology_id === ontology).map((item) => {
        const key = `draft:${item.id}:${item.revision}`;
        return <p key={key}>草稿 {item.id.slice(-8)} · 修订 {item.revision} <Button disabled={busy} onClick={() => compare(key)}>{comparisonLabel(key)}</Button></p>;
      })}
      {!versions.length && <p>还没有独立发布的映射。</p>}
      {versions.map((row) => <section key={row.mapping_id} className="panel">
        <strong>M{row.seq} · {({ verified: '已验证', tested: '已试查', withdrawn: '已撤回' })[row.status]}</strong>
        <p>{row.base_release_id} · {row.content_digest.slice(7, 19)}<br/>{row.note} {row.created_at}</p>
        {row.latest_verification && <p>最近验证：{row.latest_verification.execution_kind.toUpperCase()} · {row.latest_verification.adapter_revision} · 来源修订 {row.latest_verification.source_revision}</p>}
        {row.status !== 'withdrawn' && <>
          <Button disabled={busy} onClick={() => { setParent(row.mapping_id); setDraft(null); setTab('edit'); }}>继承人工绑定</Button>
          <Button disabled={busy} onClick={() => { setValue(''); setAction({ row, op: 'verify' }); }}>申请验证</Button>
          <Button disabled={busy} onClick={() => { setValue(''); setAction({ row, op: 'withdraw' }); }}>撤回版本</Button>
        </>}
        <Button disabled={busy} onClick={() => compare(row.mapping_id)}>{comparisonLabel(row.mapping_id)}</Button>
        {action?.row.mapping_id === row.mapping_id && <section>
          <Field label={action.op === 'verify' ? '已完成的评测运行 ID' : '撤回原因'} hint={action.op === 'verify'
            ? '系统将核对实际字段和对象覆盖。' : '撤回后无法恢复，已选用空间将暂停依赖此版本的查询。'}>
            <input value={value} maxLength={500} onChange={(event) => setValue(event.target.value)} />
          </Field>
          <Button disabled={busy} onClick={() => setAction(null)}>取消</Button>
          <Button disabled={busy || !value.trim()} onClick={() => run(async () => {
            await api(`/mappings/${row.mapping_id}/${action.op}`, action.op === 'verify' ? { run_id: value.trim() }
              : { ontology_id: ontology, revision: row.revision, note: value.trim() });
            await showVersions();
          })}>{action.op === 'verify' ? '提交验证' : '确认撤回'}</Button>
        </section>}
      </section>)}
      {diff && <section className="panel"><strong>{side(diff.left)} → {side(diff.right)}</strong>
        <p>映射差异 {diff.total ?? diff.changes.length} 项{diff.truncated && ' · 仅展示前 500 项'}{diff.edits_changed && ' · 人工绑定已变更'}{diff.definition_changed && ' · 业务定义已变更'}</p>
        {diff.changes.map((item, index) => <p key={index}>{item.object}{item.field && `.${item.field}`} · {item.kind}
          {diff.reasons?.some((reason) => reason.object === item.object && reason.field === item.field && reason.reason === 'manual_edit') && ' · 人工修改'}
          <br/>{JSON.stringify(item.before ?? null)} → {JSON.stringify(item.after ?? null)}</p>)}
      </section>}
    </> : !supported ? <Alert>{source.target?.mapping_requirement === 'not_applicable' ? '原生问答无需映射。' : '当前来源尚无可用的结构发现适配器。'}</Alert> : ontology && <>
      <Field label="正式版本"><select disabled={busy} value={release} onChange={(event) => { setRelease(event.target.value); setDraft(null); }}>
        <option value="">请选择版本</option>
        {releases.map((row) => <option key={row.release_id} value={row.release_id}>{row.version}</option>)}
      </select></Field>
      {parent && <p>继承版本 {versions.find((row) => row.mapping_id === parent)?.seq} 的人工绑定
        <Button disabled={busy} onClick={() => setParent('')}>取消继承</Button></p>}
      {source.provider === 'nl2sql_template' && <Field label="手工表结构（可选）" hint="无结构端点时填写表名和列名，仍需在实际目标执行只读试查。">
        <textarea rows={3} placeholder={'{"items":["id","value"]}'} value={manual} onChange={(event) => setManual(event.target.value)} />
      </Field>}
      <Button disabled={busy || !release} onClick={create}>生成新草稿</Button>
      {history.filter((row) => row.package_ref.ontology_id === ontology && row.package_ref.release_id === release).map((row) =>
        <Button key={row.id} disabled={busy} onClick={() => run(async () => setDraft(await api(`/mapping-drafts/${row.id}`)))}>继续 {row.id.slice(-8)}</Button>)}
      {draft && <>
        {draft.graph_import && <label><input type="checkbox" checked={confirmGraph} disabled={busy || checking}
          onChange={(event) => setConfirmGraph(event.target.checked)} />仅向专用试查实例的临时范围导入，试查后回滚。不修改业务图，正式导入另行确认。</label>}
        {draft.mode === 'api' && <Field label="本次试查参数 JSON" hint="按资源填写。仅用于本次请求，不保存到草稿或版本。">
          <textarea rows={3} value={parameters} onChange={(event) => setParameters(event.target.value)} />
        </Field>}
        <p role="status">修订 {draft.revision} · 修改自动保存 · {checking ? '正在试查' : trial.state === 'passed' ? '试查通过，10 分钟内有效' : trial.state === 'cancelled' ? '已取消' : trial.state === 'failed' ? `试查失败：${trial.code}` : '待试查'}</p>
        {trial.problems?.map((item, index) => <Alert key={index}>{item.object}.{item.field} → {item.table}.{item.column}：
          {item.kind === 'table_missing' ? '目标资源不存在' : item.kind === 'type_mismatch' ? issueLabels.type_mismatch : '目标字段不存在'}</Alert>)}
        {trial.state === 'passed' && source.workspace_ref?.purpose === 'search' &&
          <ToolEvaluation key={draft.id} {...{ draft, source, onRun, run, busy }} />}
        {source.mode === 'dataset' && <Alert>只读试查将使用独立临时库，结束后自动清理。</Alert>}
        {draft.issues.map((item, index) => <Alert key={index}>{item.object}：{issueLabels[item.code]} {item.fields?.join('、')}
          {item.code === 'unresolved_edit' && <Button disabled={busy} onClick={() => run(async () => setDraft(await api(record,
            { revision: draft.revision, edits: [{ op: 'reset_field', object: item.object, field: item.fields[0] }] }, 'PATCH')))}>还原</Button>}
        </Alert>)}
        {Object.entries(draft.definitions).map(([name, definition]) => <ObjectEditor key={`${draft.id}:${name}`}
          saveOperation={(extension) => run(async () => setDraft(await api(record,
            { revision: draft.revision, binding_extension: extension }, 'PATCH')))}
          {...{ name, definition, busy, draft }} edit={(change) => run(async () => setDraft(await api(record,
            { revision: draft.revision, edits: [change] }, 'PATCH')))} />)}
      </>}
    </>}
  </Modal>;
}
