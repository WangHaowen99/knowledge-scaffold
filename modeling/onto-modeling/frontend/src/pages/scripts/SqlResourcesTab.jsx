// SQL 只作为辅助文本资源保存、预览和随包发布。
import { useCallback, useEffect, useRef, useState } from 'react';
import { useApp, useProject } from '../../app/context.js';
import { errorText } from '../../api/errors.js';
import { toast } from '../../app/toast.jsx';
import { isLocked } from '../../state/readonly.js';
import CodeEditor from '../../components/cm/CodeEditor.jsx';
import { Button, Modal, Note } from '../../ui/index.jsx';
import { useProjectEvent } from '../plugin/parts.jsx';

export function sqlPaths(nodes) {
  return nodes.flatMap((node) => node.type === 'dir' ? sqlPaths(node.children || [])
    : node.path.toLowerCase().endsWith('.sql') ? [node.path] : []);
}

export default function SqlResourcesTab({ initialPath = '' }) {
  const { api, services } = useApp();
  const { pid, scope } = useProject();
  const [paths, setPaths] = useState([]);
  const [path, setPath] = useState(initialPath);
  const [file, setFile] = useState(null);
  const [text, setText] = useState('');
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [line, setLine] = useState('1');
  const generation = useRef(0);

  const refresh = useCallback(async () => {
    try {
      const result = await api.fileTree(pid, { root: 'ontology/scripts' });
      const next = sqlPaths(result.tree || []);
      setPaths(next);
      setPath((current) => next.includes(current) ? current : next[0] || '');
    } catch (e) { setError(e); }
  }, [api, pid]);
  useEffect(() => { refresh(); }, [refresh]);
  useProjectEvent('workspace.changed', refresh);
  useEffect(() => { if (initialPath) setPath(initialPath); }, [initialPath]);

  const load = useCallback(async (position) => {
    const current = ++generation.current;
    setBusy(true);
    setError(null);
    try {
      const result = position ? await api.fileSegment(pid, path, position) : await api.fileContent(pid, path);
      if (current !== generation.current) return;
      setFile(result);
      setText(result.content);
    } catch (e) {
      if (current !== generation.current) return;
      setError(e);
      setFile(e.details?.revision ? { revision: e.details.revision, unreadable: true } : null);
    } finally { if (current === generation.current) setBusy(false); }
  }, [api, pid, path]);
  useEffect(() => {
    setFile(null);
    setText('');
    if (path) load();
    return () => { generation.current += 1; };
  }, [path, load]);

  const download = async () => {
    try {
      const query = new URLSearchParams({ path, download: 'true' });
      await services.download(`/projects/${encodeURIComponent(pid)}/files/raw?${query}`, path.split('/').pop());
    } catch (e) { toast(errorText(e), 'alert'); }
  };
  const save = async () => {
    setBusy(true);
    try {
      const result = await api.saveFileContent(pid, { path, content: text, base_revision: file.revision });
      setFile({ ...file, ...result, content: text });
      toast('已保存 SQL 辅助资源', 'check');
    } catch (e) { setError(e); }
    finally { setBusy(false); }
  };
  const remove = async () => {
    setBusy(true);
    try {
      await api.deleteFile(pid, path, file.revision);
      setConfirm(false);
      await refresh();
      toast('已删除 SQL 辅助资源', 'check');
    } catch (e) { setConfirm(false); setError(e); }
    finally { setBusy(false); }
  };
  const locked = isLocked(scope, { path }) || !!file?.lock;
  const paged = file?.paged_preview || file?.has_more !== undefined;
  const dirty = !!file && !file.unreadable && text !== file.content;
  return (
    <div className="card"><div className="card-b">
      <div className="row g8 mb8">
        <label>SQL 辅助资源 <select value={path} disabled={busy || dirty} onChange={(e) => setPath(e.target.value)}>
          {!paths.length ? <option value="">暂无 SQL 资源</option> : null}
          {paths.map((value) => <option key={value} value={value}>{value}</option>)}
        </select></label>
        {path ? <Button size="sm" disabled={busy || dirty} onClick={() => load()}>刷新</Button> : null}
        {path ? <Button size="sm" onClick={download}>下载原文件</Button> : null}
        {file?.revision ? <Button size="sm" kind="danger" disabled={busy || locked} onClick={() => setConfirm(true)}>删除</Button> : null}
      </div>
      {error ? <Note tone="red">{errorText(error)}</Note> : null}
      {busy ? <div role="status">正在读取或保存…</div> : null}
      {file && !file.unreadable ? <>
        {paged ? <div className="row g8 mb8">
          <span>第 {file.start_line}–{file.end_line} 行，共 {file.total_lines} 行；分页预览只读</span>
          <Button size="sm" disabled={busy || !file.has_more} onClick={() => load({ offset: file.next_offset, revision: file.revision })}>下一页</Button>
          <label>跳转行号 <input type="number" min="1" max={file.total_lines || 1} value={line} onChange={(e) => setLine(e.target.value)} /></label>
          <Button size="sm" disabled={busy || !Number.isInteger(Number(line)) || Number(line) < 1 || Number(line) > file.total_lines} onClick={() => load({ startLine: Number(line), revision: file.revision })}>跳转</Button>
        </div> : null}
        <CodeEditor key={`${path}-${file.revision}-${file.offset || 0}-${busy}-${locked}`} value={text} onChange={setText} readOnly={busy || locked || paged || !!file.truncated} />
        {!paged ? <Button className="mt8" size="sm" kind="primary" disabled={busy || locked || !!file.truncated || !dirty} onClick={save}>保存</Button> : null}
      </> : null}
      <Modal open={confirm} onClose={() => setConfirm(false)} title="删除 SQL 辅助资源？" sub={path}
        foot={<><Button disabled={busy} onClick={() => setConfirm(false)}>取消</Button><Button kind="danger" disabled={busy || locked} onClick={remove}>确认删除</Button></>} />
    </div></div>
  );
}
