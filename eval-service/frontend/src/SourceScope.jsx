import React, { useEffect, useId, useRef, useState } from 'react';
import { api } from './api.js';
import { graphProvider, scopeErrors, scopeOf } from './domain.js';
import { Button, Field } from './ui.jsx';
import { WorkspaceBinding } from './WorkspaceBinding.jsx';

function WorkspaceValue({ value, change, busy, error }) {
  const list = useId();
  const input = useRef(null);
  const [items, setItems] = useState([]);
  const [open, setOpen] = useState(false);
  const [failed, setFailed] = useState(false);
  const [active, setActive] = useState(-1);
  useEffect(() => {
    if (open) document.getElementById(list)?.scrollIntoView({ block: 'nearest' });
  }, [list, open, items]);
  useEffect(() => {
    let live = true;
    api('/workspaces').then((result) => { if (live) setItems(result.items); }, () => { if (live) setFailed(true); });
    return () => { live = false; };
  }, []);
  function closeOptions() {
    setOpen(false);
    setActive(-1);
  }
  function choose(id) {
    change('workspace_value', id);
    closeOptions();
    input.current?.focus({ preventScroll: true });
  }
  function keyDown(event) {
    if (event.key === 'Escape' && open) {
      event.preventDefault();
      event.stopPropagation();
      closeOptions();
    } else if (['ArrowDown', 'ArrowUp'].includes(event.key) && items.length) {
      event.preventDefault();
      setOpen(true);
      setActive((current) => {
        const index = event.key === 'ArrowDown' ? (current + 1) % items.length : (current <= 0 ? items.length : current) - 1;
        requestAnimationFrame(() => document.getElementById(`${list}-${index}`)?.scrollIntoView({ block: 'nearest' }));
        return index;
      });
    } else if (open && active >= 0 && event.key === 'Enter') {
      event.preventDefault();
      choose(items[active].id);
    }
  }
  return <div className="graph-value" onBlur={(event) => {
    if (!event.currentTarget.contains(event.relatedTarget)) closeOptions();
  }} onKeyDown={keyDown}>
    <Field label="Workspace 隔离值 *" error={error} hint={failed ? '无法加载工作空间列表，仍可输入已授权的图库隔离值。' : '输入图库中的值或选择空间 ID。留空无法生成 Mapping 或评测。'}>
      <input ref={input} role="combobox" aria-expanded={open} aria-controls={open ? list : undefined} aria-activedescendant={open && active >= 0 ? `${list}-${active}` : undefined}
        placeholder="输入图库中的隔离值" value={value} autoComplete="off" spellCheck={false} disabled={busy}
        onChange={(event) => choose(event.target.value)} />
    </Field>
    <button type="button" aria-label="从已有工作空间选取 ID" className="scope-toggle" disabled={busy}
      aria-expanded={open} onClick={() => { input.current?.focus(); setOpen(!open); setActive(-1); }}><svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M3 6l5 5 5-5" stroke="currentColor" strokeWidth="1.6" fill="none" /></svg></button>
    {open && <div className="scope-options" id={list} role="listbox" aria-label="已有工作空间">
      <small>{items.length ? '已有工作空间 · 仅填入隔离值' : '暂无可选空间，可直接输入隔离值'}</small>
      {items.map((item, index) => <button type="button" key={item.id} id={`${list}-${index}`} role="option" tabIndex={-1}
        aria-selected={value === item.id} className={active === index ? 'highlighted' : ''}
        onClick={() => choose(item.id)}>{item.name !== item.id && <span>{item.name}</span>}<code>{item.id}</code></button>)}
    </div>}
  </div>;
}

export function SourceScope({ form, change, busy, onStatus, onImport, submitted }) {
  const values = form.connection;
  const errors = scopeErrors(form, values);
  const importing = form.import_data;
  const enabled = !!values.ontology_property?.trim();
  const field = (key, label, hint) => <Field label={label} hint={hint} error={errors[key]}>
    <input value={values[key] ?? ''} autoComplete="off" spellCheck={false} disabled={busy}
      onChange={(event) => change(key, event.target.value)} />
  </Field>;
  return <section className="connection-scope" aria-label="数据隔离">
    <div className="section-title"><h3>数据隔离</h3>
      {onImport && <div className="scope-modes">
        <label><input type="radio" name="graph-mode" disabled={busy} checked={!importing} onChange={() => onImport(false)} />查询已有数据</label>
        <label><input type="radio" name="graph-mode" disabled={busy} checked={!!importing} onChange={() => onImport(true)} />导入业务数据</label>
      </div>}
    </div>
    <div className={`graph-pairs${importing ? ' import-pair' : ''}`}>
      {field('workspace_property', 'Workspace 隔离字段 *', importing ? '图节点上存放工作空间 ID 的属性名。' : '图节点上标记数据所属范围的属性名。')}
      {importing ? <WorkspaceBinding value={values.workspace_value} onChange={(value) => change('workspace_value', value)}
        onStatus={onStatus} workspaceProperty={values.workspace_property ?? ''} propertyError={errors.workspace_property}
        valueError={submitted && errors.workspace_value} savedScopeValue={form.connection_view?.workspace_value} locked={busy} />
        : <WorkspaceValue value={values.workspace_value || ''} change={change} busy={busy} error={(submitted || values.workspace_value) && errors.workspace_value} />}
    </div>
    <div className="graph-pairs">
      {field('ontology_property', `Ontology 隔离字段${importing ? ' *' : '（可选）'}`, importing ? '导入时必须按知识包隔离。' : '图中没有此属性时，请留空。')}
      <Field label="Ontology 隔离值" error={errors.ontology_value} hint={importing ? null : !enabled ? '仅按 Workspace 筛选。' : values.ontology_value?.trim() ? '固定使用此值，不随知识包变化。' : '留空按当前知识包 ID 筛选；不筛选请清空隔离字段。'}>
        <input value={importing || !enabled ? '' : values.ontology_value || ''} autoComplete="off" readOnly={importing} disabled={busy || !enabled}
          placeholder={importing ? '使用当前知识包 ID' : enabled ? '默认使用当前知识包 ID' : '不按知识包筛选'}
          onChange={(event) => change('ontology_value', event.target.value)} />
      </Field>
    </div>
  </section>;
}

function ReferenceScope({ reference }) {
  const [scope, setScope] = useState(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let live = true;
    api('/workspace-graph-scope', JSON.parse(reference)).then((result) => {
      if (live) setScope(result);
    }, (reason) => { if (live) setError(reason.message); });
    return () => { live = false; };
  }, [reference]);
  if (!scope) return <small role="status">{error || '正在读取来源工作空间的隔离配置…'}</small>;
  return <ScopeConditions scope={scope} reference />;
}

function ScopeConditions({ scope, reference, importing, ontologyId }) {
  const line = (field, value, hint) => <div className="scope-condition"><code>{field}</code><span>=</span><code>{value}</code><small>{hint}</small></div>;
  return <>
    {line(scope.workspace_property, scope.workspace_value || '未配置', reference ? '来源工作空间' : importing ? '导入工作空间' : '来自数据源')}
    {scope.ontology_property ? line(scope.ontology_property, scope.ontology_value || ontologyId || '选择知识包后自动带入', reference ? '来源工作空间' : scope.ontology_value ? '固定值' : '当前知识包 ID') : <small>不按 Ontology 筛选</small>}
  </>;
}

export function ScopeSummary({ source, ontologyId, onEdit }) {
  if (!source || !graphProvider(source.provider || source.target?.provider_id)) return null;
  const reference = source.mode === 'workspace' && JSON.stringify(source.workspace_ref);
  return <section className="scope-summary" aria-label="生效的数据隔离范围">
    <div><strong>{source.import_data ? '导入范围' : '数据隔离'}</strong>{onEdit && !reference && <Button variant="text" onClick={onEdit}>编辑数据源</Button>}</div>
    {reference ? <ReferenceScope key={reference} reference={reference} /> : <ScopeConditions scope={scopeOf(source)} ontologyId={ontologyId} importing={source.import_data} />}
  </section>;
}
