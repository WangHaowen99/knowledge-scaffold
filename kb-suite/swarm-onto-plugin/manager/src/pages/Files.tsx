// 文件 (ontology-package/v1 §5): the package tree, Markdown preview or source
// with line numbers and highlighting, scripts highlighted, history and download.

import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { fileKind, formatSize } from '../logic/format.ts';
import { defaultOpen, foldTree, rowsFor } from '../logic/fileTree.ts';
import { highlight, langOf, parseMarkdown, type Block, type Inline } from '../logic/markdown.ts';
import { Fi, Tap, TBtn, toast } from '../ui/common.tsx';
import { Icon } from '../ui/Icon.tsx';
import { useApi, useLoad } from '../ui/load.ts';
import type { PkgCtx } from './PackagePage.tsx';

function useHeight(ref: React.RefObject<HTMLElement>, fallback: number): number {
  const [h, setH] = useState(fallback);
  useEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const ro = new ResizeObserver(() => setH(el.clientHeight || fallback));
    ro.observe(el);
    return () => ro.disconnect();
  }, [ref, fallback]);
  return h;
}

export function FilesTab({ ctx }: { ctx: PkgCtx }) {
  const api = useApi();
  const tree = useLoad(`p:${ctx.pid}:${ctx.ver}:files`, () => api.files(ctx.pid, ctx.ver));
  const nodes = useMemo(() => tree.data ?? [], [tree.data]);
  // with nothing selected, open the package's main object: the centre onto-hub picks for the graph
  const main = useLoad(ctx.route.sel ? null : `p:${ctx.pid}:${ctx.ver}:graph:two:`, () => api.graph(ctx.pid, ctx.ver, null, 'two_hop'));
  const mainKey = main.data?.nodes.find((n) => n.hop === 0)?.key;
  const firstFile = useMemo(() => {
    const files = nodes.filter((n) => n.kind === 'file');
    const byMain = mainKey ? files.find((n) => n.path.split('/').pop()?.replace(/\.[^.]+$/, '') === mainKey) : undefined;
    return (byMain ?? files.find((n) => n.path.startsWith('objects/')) ?? files[0])?.path ?? null;
  }, [nodes, mainKey]);
  const path = ctx.route.sel ?? (main.loading ? null : firstFile);
  const file = useLoad(path ? `p:${ctx.pid}:${ctx.ver}:file:${path}` : null, () => api.file(ctx.pid, ctx.ver, path as string), { keep: true });
  const [view, setView] = useState<'pre' | 'src'>('pre');
  const [open, setOpen] = useState<Set<string> | null>(null);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const treeRef = useRef<HTMLDivElement>(null);
  const height = useHeight(treeRef, 668);

  const openDirs = open ?? defaultOpen(nodes);
  const rows = foldTree(nodes, openDirs, expanded, path, rowsFor(height));
  const toggle = (dir: string) => {
    const next = new Set(openDirs);
    if (next.has(dir)) next.delete(dir);
    else next.add(dir);
    setOpen(next);
  };
  const select = (p: string) => ctx.move({ sel: p }, { replace: true });

  const name = path?.split('/').pop() ?? '';
  const lang = path ? langOf(path) : 'text';
  const isMd = lang === 'md';
  const node = nodes.find((n) => n.path === path);
  const text = file.data?.text ?? '';
  const entryId = file.data?.entryId ?? null;

  const download = () => {
    if (!path || !file.data) return;
    const url = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = name;
    a.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const openLink = (label: string) => {
    const hit = nodes.find((n) => n.kind === 'file' && n.path.split('/').pop()?.replace(/\.[^.]+$/, '') === label);
    if (hit) select(hit.path);
    else ctx.move({ tab: 'g', sel: `object:${label}` });
  };

  return (
    <>
      <div className="trace">
        <span style={{ color: '#71717a' }}>{path?.includes('/') ? path.split('/')[0] : '本体包'}</span>
        <span className="to"><Icon name="right" /></span>
        <b style={{ color: '#18181b', fontWeight: 600 }}>{name}</b>
        <span className="sp" />
        <TBtn icon="graph" onClick={() => (entryId ? ctx.move({ tab: 'g', sel: entryId }) : toast('这个文件不是条目'))}>在图谱中看</TBtn>
        {isMd && (
          <div className="seg2">
            <Tap className={view === 'pre' ? 'on' : ''} k="fv:pre" onClick={() => setView('pre')}><Icon name="eye" />预览</Tap>
            <Tap className={view === 'src' ? 'on' : ''} k="fv:src" onClick={() => setView('src')}><Icon name="code" />源码</Tap>
          </div>
        )}
      </div>
      <div className="split pane" style={{ marginTop: 14, gap: 16 }}>
        <div className="ftree" ref={treeRef}>
          {rows.map((r) => {
            const pad = { paddingLeft: 6 + r.depth * 18 };
            if (r.kind === 'more') {
              return (
                <div key={`more${r.path}`} className="fr more" style={{ paddingLeft: 46 }} role="button" tabIndex={0} onClick={() => setExpanded(new Set([...expanded, r.path]))}>
                  另 {r.hidden} 个
                </div>
              );
            }
            if (r.kind === 'dir') {
              return (
                <div key={r.path} className="fr" style={pad} role="button" tabIndex={0} onClick={() => toggle(r.path)}>
                  <span className="cv"><Icon name={r.open ? 'down' : 'right'} /></span>
                  <span className="fo"><Icon name={r.open ? 'folderOpen' : 'folder'} /></span>
                  <span>{r.name}</span><span className="c num">{r.count}</span>
                </div>
              );
            }
            return (
              <div key={r.path} className={`fr${r.path === path ? ' on' : ''}`} style={pad} data-k={`f:${r.path}`} role="button" tabIndex={0} onClick={() => select(r.path)}>
                <span className="cv" /><Fi t={fileKind(r.name)} cls="sm" /><span>{r.name}</span>
              </div>
            );
          })}
        </div>
        <div className="mdv">
          <div className="mh">
            <Fi t={fileKind(name)} cls="xl" />
            <div><div className="t">{name}</div><div className="p" style={{ color: '#71717a' }}>{[formatSize(node?.size), `v${ctx.ver}`].filter(Boolean).join(' · ')}</div></div>
            <span className="sp" />
            <TBtn icon="history" onClick={() => (entryId ? ctx.move({ tab: 'l', sel: entryId }) : toast('只有条目有版本记录'))}>历史</TBtn>
            <TBtn icon="download" onClick={download}>下载</TBtn>
          </div>
          {file.error && <div className="mb"><div className="errline"><Icon name="x" />{file.error.message}</div></div>}
          {file.data && (isMd && view === 'pre'
            ? <div className="mb" data-k="fpre"><Preview blocks={parseMarkdown(text)} onLink={openLink} /></div>
            : <div className="mb src" data-k="fsrc"><Code text={text} lang={lang} /></div>)}
        </div>
      </div>
    </>
  );
}

function Code({ text, lang }: { text: string; lang: ReturnType<typeof langOf> }) {
  const lines = highlight(text, lang);
  return (
    <div className="code">
      {lines.map((spans, i) => (
        <span key={i}>
          <span className="ln">{i + 1}</span>
          {spans.map((s, j) => (s.cls ? <span key={j} className={s.cls}>{s.text}</span> : s.text))}
          {i < lines.length - 1 ? '\n' : ''}
        </span>
      ))}
    </div>
  );
}

function Inl({ parts, onLink }: { parts: Inline[]; onLink: (label: string) => void }) {
  return (
    <>
      {parts.map((p, i) => {
        if (p.t === 'link') return <a key={i} role="button" tabIndex={0} onClick={() => onLink(p.v)}>{p.v}</a>;
        if (p.t === 'b') return <b key={i}>{p.v}</b>;
        if (p.t === 'code') return <code key={i}>{p.v}</code>;
        if (p.t === 'cite') return <span key={i} className="cite"><Fi t={fileKind(p.file, 'pdf')} />{p.file}{p.loc ? ` · ${p.loc}` : ''}</span>;
        return p.v;
      })}
    </>
  );
}

function Preview({ blocks, onLink }: { blocks: Block[]; onLink: (label: string) => void }) {
  const out: ReactNode[] = blocks.map((b, i) => {
    switch (b.t) {
      case 'fm':
        return <div className="fm" key={i}>{b.items.map((it) => <span key={it.key}>{it.key} <code>{it.value}</code></span>)}</div>;
      case 'h1':
        return <h1 key={i}>{b.text}</h1>;
      case 'h2':
        return <h2 key={i}>{b.text}</h2>;
      case 'p':
        return <p key={i}><Inl parts={b.inl} onLink={onLink} /></p>;
      case 'table':
        return (
          <table key={i}>
            <tbody>
              <tr>{b.head.map((h, j) => <th key={j}><Inl parts={h} onLink={onLink} /></th>)}</tr>
              {b.rows.map((r, j) => <tr key={j}>{r.map((c, k) => <td key={k}><Inl parts={c} onLink={onLink} /></td>)}</tr>)}
            </tbody>
          </table>
        );
      default:
        return <ul key={i}>{b.items.map((it, j) => <li key={j}><Inl parts={it} onLink={onLink} /></li>)}</ul>;
    }
  });
  return <>{out}</>;
}
