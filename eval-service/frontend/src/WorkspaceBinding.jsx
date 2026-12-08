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

export function WorkspaceBinding({ value, onChange, ontologyId = '', onStatus, locked = false, workspaceProperty, savedScopeValue = '', usingSavedScope = false }) {
  const graph = workspaceProperty !== undefined;
  const [items, setItems] = useState(null);
  const [selected, setSelected] = useState(null);
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState('');
  const [scopeValue, setScopeValue] = useState('');
  const [error, setError] = useState('');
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
  }, [value, ontologyId, revision]);

  function choose(id) {
    if (id !== value) {
      onStatus(id ? 'loading' : 'missing');
      onChange(id);
    }
  }

  function closeCreate() {
    setCreating(false);
    setName('');
    setScopeValue('');
  }

  async function create() {
    const input = { name: name.trim(), id: scopeValue.trim() };
    const request = requestId('workspace', JSON.stringify(input));
    setBusy(true);
    setError('');
    try {
      const item = await api('/workspaces', { ...input, request_id: request.id });
      request.done();
      setItems((current) => [...(current || []).filter((other) => other.id !== item.id), item]);
      choose(item.id);
      closeCreate();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  const options = workspaceOptions(items || []);
  const invalidScope = !!scopeValue.trim() && !/^[a-z][a-z0-9_-]{0,63}$/.test(scopeValue.trim());
  const matchingWorkspace = graph && items?.find((item) => item.id === scopeValue.trim());
  const usesSavedValue = !!savedScopeValue && scopeValue.trim() === savedScopeValue;
  const propertyLabel = workspaceProperty?.trim() || '上方 Workspace 隔离字段';
  const hint = usingSavedScope
    ? '已选中此数据源保存的工作空间。查询原范围时可直接继续。'
    : graph
      ? '查询已有图数据时，选择与图中隔离值对应的工作空间。没有对应空间时，用原隔离值新建。'
      : '评测会在所选空间导入并激活知识包版本';
  return (
    <div className="source-scope" aria-label="工作空间">
      <Field label="工作空间" hint={hint}>
        <select value={value} disabled={busy || locked || !items} onChange={(event) => choose(event.target.value)}>
          <option value="">请选择本人独占的工作空间</option>
          {value && !options.some((item) => item.id === value) && <option value={value}>{selected?.name || '已绑定的工作空间'}</option>}
          {options.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
        </select>
      </Field>
      {error && <Alert tone="red">{error}</Alert>}
      <div className="actions">
        {error && <Button disabled={busy} onClick={() => setRevision((old) => old + 1)}>重新检查工作空间</Button>}
        {!creating && <Button disabled={busy || locked || !items} onClick={() => {
          setScopeValue(savedScopeValue);
          setCreating(true);
        }}>新建工作空间</Button>}
      </div>
      {creating && (
        <>
          <div className="form-grid">
            {!matchingWorkspace && <Field label="工作空间名称"><input value={name} maxLength={120} disabled={busy || locked} onChange={(event) => setName(event.target.value)} /></Field>}
            {graph && <Field
              label="工作空间 ID（可选）"
              hint={
                <>
                  {usesSavedValue && '已填入此数据源保存的隔离值。'}
                  {matchingWorkspace && `此 ID 对应工作空间「${matchingWorkspace.name}」，可直接使用。`}
                  可自定义 ID，也可清空后由系统自动生成。使用新 ID 后，只会查询 <code>{propertyLabel}</code> 匹配新值的图数据。
                </>
              }
              error={invalidScope && '须以小写字母开头，最多 64 个小写字母、数字、连字符或下划线'}
            >
              <input value={scopeValue} maxLength={64} autoComplete="off" spellCheck={false} disabled={busy || locked} onChange={(event) => setScopeValue(event.target.value)} />
            </Field>}
          </div>
          <div className="actions">
            <Button disabled={busy || locked} onClick={closeCreate}>取消新建</Button>
            {matchingWorkspace
              ? <Button disabled={busy || locked} onClick={() => {
                  choose(matchingWorkspace.id);
                  closeCreate();
                }}>使用已有工作空间</Button>
              : <Button busy={busy} disabled={locked || !name.trim() || invalidScope} onClick={create}>确认创建工作空间</Button>}
          </div>
        </>
      )}
    </div>
  );
}
