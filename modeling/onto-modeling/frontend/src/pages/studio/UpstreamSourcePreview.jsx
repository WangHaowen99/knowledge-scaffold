import { useEffect, useId, useRef, useState } from 'react';
import { useApp, useProject } from '../../app/context.js';
import { errorText } from '../../api/errors.js';
import { Button, Note } from '../../ui/index.jsx';

export default function UpstreamSourcePreview({ entry, item, anchor = '', onClose }) {
  const { api, services } = useApp();
  const { pid } = useProject();
  const dialog = useRef(null);
  const title = useId();
  const [data, setData] = useState(null);
  const [offset, setOffset] = useState(0);
  const [textOffset, setTextOffset] = useState(0);
  const [error, setError] = useState('');
  useEffect(() => {
    dialog.current?.showModal();
  }, []);
  useEffect(() => {
    let alive = true;
    setData(null);
    setError('');
    api.upstreamMaterialRead(pid, { entry, path: item.path, dependency: item.dependency, anchor, offset, text_offset: textOffset })
      .then((result) => { if (alive) setData(result); })
      .catch((failure) => { if (alive) setError(errorText(failure)); });
    return () => { alive = false; };
  }, [api, pid, entry, item.path, item.dependency, anchor, offset, textOffset]);
  const download = async () => {
    try {
      const params = new URLSearchParams({ entry, path: item.path, dependency: item.dependency });
      await services.download(`/projects/${encodeURIComponent(pid)}/deps/materials/raw?${params}`, item.path.split('/').pop());
    } catch (failure) { setError(errorText(failure)); }
  };
  return (
    <dialog ref={dialog} className="stt-upstream-dialog" aria-labelledby={title} onClose={onClose}>
      <div className="row mb12">
        <h1 id={title} className="grow">{item.path.startsWith('research/') ? '上游分析报告' : item.path.startsWith('reports/') ? '上游检查报告' : '上游原始资料'}</h1>
        <Button autoFocus size="sm" onClick={() => dialog.current?.close()}>关闭</Button>
      </div>
      <p className="sm">{item.path}</p>
      <p className="xs muted mb12">来源版本 {data?.source?.version || item.source?.version || '不可用'} · {data?.source?.release_id || item.source?.release_id || ''}</p>
      <Button size="sm" icon="download" onClick={download}>下载该版本原文件</Button>
      {error ? <div role="alert" className="mt12"><Note tone="amber">{error}</Note></div> : null}
      {!data && !error ? <p className="mt12">正在读取原文…</p> : null}
      {data?.status !== 'ok' && data ? <Note tone="amber" className="mt12">{data.reason || '该版本资料没有可读文本，请下载原文件查看'}</Note> : null}
      {data?.anchor_found === false ? <Note tone="amber" className="mt12">该版本原文中没有这个位置。</Note> : null}
      <div className="mt12">
        {(data?.segments || []).map((segment, index) => (
          <section key={`${offset}:${index}`} className="mb12">
            <b className="xs">{segment.anchor}</b>
            <pre className="stt-upstream-text">{segment.text}</pre>
            {segment.next_text_offset != null ? <Button size="xs" onClick={() => { setOffset(offset + index); setTextOffset(segment.next_text_offset); }}>继续读取此段</Button> : null}
          </section>
        ))}
      </div>
      <div className="row mt12">
        {offset || textOffset ? <Button size="sm" onClick={() => { setOffset(0); setTextOffset(0); }}>回到开头</Button> : null}
        {data?.next_offset != null ? <Button size="sm" onClick={() => { setOffset(data.next_offset); setTextOffset(0); }}>下一页</Button> : null}
      </div>
    </dialog>
  );
}
