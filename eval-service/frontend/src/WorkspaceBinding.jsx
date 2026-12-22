import React, { useEffect, useState } from 'react';
import { api, requestId } from './api.js';
import { Alert, Button, Field } from './ui.jsx';

function workspaceOptions(items) {
  const labeled = items.map((item) => {
    const date = new Date(item.created_at || '');
    const created = Number.isNaN(date.getTime())
      ? '创建时间未知'
      : `创建于 ${date.toLocaleString('zh-CN', { hour12: false })}`;
    return { ...item, label: `${item.name} · ${created}` };
  });
  const counts = new Map();
  for (const { label } of labeled) counts.set(label, (counts.get(label) || 0) + 1);
  const seen = new Map();
  return labeled.map((item) => {
    const { label } = item;
    if (counts.get(label) === 1) return item;
    const count = (seen.get(label) || 0) + 1;
    seen.set(label, count);
    return { ...item, label: `${label} · 第 ${count} 项` };
  });
}

export function WorkspaceBinding({ value, onChange, ontologyId = '', onStatus, locked = false, workspaceProperty, propertyError, valueError, savedScopeValue = '', optional = false }) {
  const graph = workspaceProperty !== undefined;
  const [items, setItems] = useState(null);
  const [selected, setSelected] = useState(null);
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState('');
  const [scopeValue, setScopeValue] = useState('');
  const [error, setError] = useState('');
  const [createError, setCreateError] = useState('');
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0);
  const path = (id) => `/workspaces/${encodeURIComponent(id)}${ontologyId ? `?ontology_id=${encodeURIComponent(ontologyId)}` : ''}`;

  useEffect(() => {
    let live = true;
    api('/workspaces').then(
      (result) => live && setItems(result.items),
      (err) => live && setError(err.message),
    );
    return () => { live = false; };
  }, [revision]);

  useEffect(() => {
    let live = true;
    setSelected(null);
    if (graph && creating) {
      onStatus('creating');
      return;
    }
    setError('');
    onStatus(value ? 'loading' : 'missing');
    if (value) {
      api(path(value)).then(
        (item) => {
          if (!live) return;
          setSelected(item);
          onStatus('ready');
        },
        (err) => {
          if (!live) return;
          setError(err.message);
          onStatus('error');
        },
      );
    }
    return () => { live = false; };
  }, [value, ontologyId, revision, graph && creating]);

  function choose(id) {
    if (id !== value) {
      onStatus(id ? 'loading' : 'missing');
      onChange(id);
    }
  }

  function closeCreate() {
    setCreating(false);
    setCreateError('');
    setName('');
    setScopeValue('');
  }

  async function create() {
    const input = { name: name.trim(), id: scopeValue.trim() };
    const request = requestId('workspace', JSON.stringify(input));
    setBusy(true);
    setCreateError('');
    try {
      const item = await api('/workspaces', { ...input, request_id: request.id });
      request.done();
      setItems((current) => [...(current || []).filter((other) => other.id !== item.id), item]);
      choose(item.id);
      closeCreate();
    } catch (err) {
      setCreateError(err.message);
    } finally {
      setBusy(false);
    }
  }

  const options = workspaceOptions(items || []);
  const invalidScope = !!scopeValue.trim() && !/^[a-z][a-z0-9_-]{0,63}$/.test(scopeValue.trim());
  const matchingWorkspace = graph && items?.find((item) => item.id === scopeValue.trim());
  const usesSavedValue = !!savedScopeValue && scopeValue.trim() === savedScopeValue;
  const rules = '仅列出本人独占的非默认工作空间，不含系统托管的评测空间。';
  const matchingSaved = items?.some((item) => item.id === savedScopeValue);
  const newButton = !creating && <Button variant={graph ? 'text' : ''} disabled={busy || locked || !items} onClick={() => {
    setScopeValue(matchingSaved ? '' : savedScopeValue);
    setCreating(true);
  }}>新建工作空间</Button>;
  const selector = <Field label={graph ? '导入工作空间 *' : optional ? '工作空间（可选）' : '工作空间 *'}
    error={!creating && valueError}
    hint={graph ? null : optional ? '使用独立 Mapping 问答时可留空。' : '评测会在所选空间导入并激活知识包版本'}>
    <select value={value || ''} disabled={busy || locked || !items || (graph && creating)} onChange={(event) => choose(event.target.value)}>
      <option value="">{graph ? !items ? error ? '工作空间加载失败' : '正在加载工作空间…' : !items.length ? '暂无可用空间，请新建' : '请选择工作空间' : '请选择本人独占的工作空间'}</option>
      {value && !options.some((item) => item.id === value) && <option value={value}>{selected?.name || (graph ? value : '已绑定的工作空间')}</option>}
      {options.map((item) => <option key={item.id} value={item.id}>{graph ? item.name : item.label}</option>)}
    </select>
  </Field>;
  const retry = error && <><Alert tone="red">{error}</Alert><Button disabled={busy} onClick={() => setRevision((old) => old + 1)}>重新检查工作空间</Button></>;
  const createForm = creating && (
        <div className={graph ? 'import-create' : undefined}>
          <div className="form-grid" onChange={() => setCreateError('')}>
            <Field label={graph ? '工作空间名称 *' : '工作空间名称'}><input autoFocus value={matchingWorkspace ? matchingWorkspace.name : name} maxLength={120} disabled={busy || locked || !!matchingWorkspace} onChange={(event) => setName(event.target.value)} /></Field>
            {graph && <Field
              label="工作空间 ID（可选）"
              hint={matchingWorkspace ? '该 ID 已存在，可直接使用对应的工作空间。' : usesSavedValue ? '已填入原隔离值，清空后自动生成 ID。' : '自定义 ID 不能与已有空间重复。'}
              error={invalidScope && '须以小写字母开头，最多 64 个小写字母、数字、连字符或下划线'}
            >
              <input value={scopeValue} placeholder="留空自动生成" maxLength={64} autoComplete="off" spellCheck={false} disabled={busy || locked} onChange={(event) => setScopeValue(event.target.value)} />
            </Field>}
          </div>
          {createError && <Alert tone="red">{createError}</Alert>}
          <div className="actions">
            <Button disabled={busy || locked} onClick={closeCreate}>取消新建</Button>
            {matchingWorkspace
              ? <Button disabled={busy || locked} onClick={() => {
                  choose(matchingWorkspace.id);
                  closeCreate();
                }}>使用已有工作空间</Button>
              : <Button variant={graph ? 'primary' : ''} busy={busy} disabled={locked || !name.trim() || invalidScope} onClick={create}>确认创建工作空间</Button>}
          </div>
        </div>
  );
  if (!graph) return <div className="source-scope" aria-label="工作空间">
    {selector}<p className="help-text">{rules}</p>{retry}<div className="actions">{newButton}</div>{createForm}
  </div>;
  return <>
    <div className="import-workspace">
      {selector}
      <div className="import-tools">
        <button type="button" className="mapping-help" aria-label="可选工作空间范围">?<span role="tooltip">{rules}</span></button>
        {newButton}
      </div>
      {!creating && retry}
    </div>
    {createForm}
    {!creating && !error && !propertyError && value && selected?.id === value &&
      <div className="import-preview" role="status">
        <span>导入时写入</span><code>{workspaceProperty.trim()} = <strong>"{value}"</strong></code><span>（工作空间 ID）</span>
      </div>}
  </>;
}
