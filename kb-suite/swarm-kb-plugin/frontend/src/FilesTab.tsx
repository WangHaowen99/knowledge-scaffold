// The 文件 tab: the knowledge base home (pipeline numbers, status bar, folder cards) or a folder, and its files.
import { AlertCircle, ArrowRight, ChevronLeft, ChevronRight, FileText, Folder, PanelLeftClose, PanelLeftOpen, RotateCcw, Search, Trash2, Upload } from 'lucide-react';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import DocDrawer from './DocDrawer';
import type { Focus } from './preview';
import { WikiPageDrawer } from './WikiTab';
import { has } from './backend';
import { ENRICH_LABEL, enrichBusy, enrichItems, formatBytes, formatTime, statusOf, typeTag } from './format';
import { ancestors, countSubfolders, folderName, relativeFolder, type FolderNode } from './folders';
import {
  completedPercent,
  folderState,
  folderStates,
  pipelineSteps,
  ringArcs,
  statusSegments,
  STATUS_OPTIONS,
  typeGroups,
  type PipelineSwitches,
  type StatusKey,
  type StatusSegment,
} from './overview';
import { accessDenied, rpc } from './rpc';
import { documentErrors, failureSummary } from './documentErrors';
import { documentListKey, DocumentListCache } from './documentListCache';
import { usePolling } from './usePolling';
import { errorText, useToast } from './toast';
import type { DocumentItem, KnowledgeBase, WikiStatus } from './types';
import type { UploadState } from './uploader';
import { uploadTypeTag } from './uploadHelpers';
import { Badge, Button, Empty, Spinner, useConfirm } from './ui';

const LIST_LIMIT = 200;

function pageNumbers(current: number, count: number) {
  if (count <= 7) return Array.from({ length: count }, (_, index) => index + 1);
  if (current <= 4) return [1, 2, 3, 4, 5, null, count];
  if (current >= count - 3) return [1, null, count - 4, count - 3, count - 2, count - 1, count];
  return [1, null, current - 1, current, current + 1, null, count];
}

function FilePager({ offset, total, shown, onChange }: {
  offset: number;
  total: number;
  shown: number | undefined;
  onChange: (offset: number) => void;
}) {
  const current = offset / LIST_LIMIT + 1;
  const count = Math.max(current, Math.ceil(total / LIST_LIMIT));
  if (count === 1) return null;
  return (
    <nav className="files-pager" aria-label="文件分页" aria-busy={shown === undefined}>
      <span className="files-pager-range" aria-live="polite" aria-atomic="true">
        {shown ? <><strong>{offset + 1}–{offset + shown}</strong> / 共 {total} 个</> : shown === undefined ? '加载中…' : '—'}
      </span>
      <div className="files-pager-controls">
        <button type="button" aria-label="上一页" disabled={current === 1} onClick={() => onChange(offset - LIST_LIMIT)}>
          <ChevronLeft size={16} aria-hidden="true" /><span>上一页</span>
        </button>
        <div className="files-pager-pages">
          {pageNumbers(current, count).map((number, index) => number === null ? (
            <span key={`gap-${index}`} className="files-pager-gap" aria-hidden="true">…</span>
          ) : (
            <button key={number} type="button" aria-label={`第 ${number} 页`} aria-current={current === number ? 'page' : undefined}
              onClick={() => onChange((number - 1) * LIST_LIMIT)}>{number}</button>
          ))}
        </div>
        <span className="files-pager-compact" aria-current="page">{current} / {count}</span>
        <button type="button" aria-label="下一页" disabled={current >= count} onClick={() => onChange(offset + LIST_LIMIT)}>
          <span>下一页</span><ChevronRight size={16} aria-hidden="true" />
        </button>
      </div>
    </nav>
  );
}

/** The home shows the first top-level folders in the same order as the sidebar. */
const HOME_CARDS = 3;
/** A folder shows its subfolders as cards while they fit one row; more become a compact list. */
const SUBFOLDER_CARDS = 4;
const SUBFOLDER_ROWS = 8;

export function TypeTag({ type }: { type: string }) {
  const kind = type.toLowerCase();
  return <span className={`type-tag type-${kind}`}>{type.toUpperCase().slice(0, 4)}</span>;
}

/** Feature switches declared in the selected knowledge base's configuration. */
function switchesOf(kb: KnowledgeBase): PipelineSwitches {
  const config = kb.config ?? {};
  const flag = (key: string) => (typeof config[key] === 'boolean' ? (config[key] as boolean) : undefined);
  return { questions: flag('questions_enabled'), wiki: flag('wiki_enabled') ?? (has(kb, 'wiki.read') ? undefined : false) };
}

/** Wiki pages of a backend whose statistics leave them out, from its Wiki status (the selected knowledge base only). */
function useWikiPages(kb: KnowledgeBase, wanted: boolean): { enabled: boolean; pages: number; partial: boolean } | null {
  const [found, setFound] = useState<{ kb: string; enabled: boolean; pages: number; partial: boolean } | null>(null);
  const load = useCallback(async () => {
    try {
      const st = await rpc.call<WikiStatus>('wiki.status', { kb_id: kb.id });
      setFound({ kb: kb.id, enabled: st.enabled, partial: Boolean(st.partial), pages: Object.values(st.pages ?? {}).reduce((n, v) => n + (v ?? 0), 0) });
    } catch { /* Optional statistics. */ }
  }, [kb.id]);
  usePolling(load, 4000, wanted);
  return found && found.kb === kb.id ? found : null;
}

function StatusRing({ segments }: { segments: StatusSegment[] }) {
  const arcs = ringArcs(segments);
  const percent = completedPercent(segments);
  const radius = 32;
  const circle = 2 * Math.PI * radius;
  const gap = arcs.length > 1 ? 1.5 : 0;
  return (
    <svg
      className="status-ring"
      viewBox="0 0 80 80"
      width="80"
      height="80"
      textAnchor="middle"
      role="img"
      aria-label={percent === null ? '还没有文件' : `已完成 ${percent}%`}
    >
      <circle cx="40" cy="40" r={radius} className="status-ring-track" />
      {arcs.map((arc) => (
        <circle
          key={arc.key}
          cx="40"
          cy="40"
          r={radius}
          className={`status-ring-arc status-ring-${arc.tone}`}
          strokeDasharray={`${Math.max(arc.length * circle - gap, 1)} ${circle}`}
          strokeDashoffset={-arc.start * circle}
          transform="rotate(-90 40 40)"
        />
      ))}
      <text x="40" y="40" className="status-ring-percent num">{percent === null ? '—' : `${percent}%`}</text>
      <text x="40" y="54" className="status-ring-label">已完成</text>
    </svg>
  );
}

function Overview({ kb, onStatus }: { kb: KnowledgeBase; onStatus: (s: StatusKey) => void }) {
  const switches = switchesOf(kb);
  const wiki = useWikiPages(kb, kb.stats.wiki_pages === undefined && switches.wiki !== false && has(kb, 'wiki.read'));
  const steps = pipelineSteps(kb.stats, {
    ...switches,
    wiki: wiki ? wiki.enabled : switches.wiki,
    wikiPages: wiki?.enabled ? wiki.pages : undefined,
    wikiPartial: wiki?.partial,
  });
  const segments = statusSegments(kb.stats);
  const itemsRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const items = itemsRef.current;
    const panel = items?.parentElement;
    if (!items || !panel) return;
    const fit = ([{ contentRect }]: ResizeObserverEntry[]) => {
      items.removeAttribute('data-layout');
      for (const layout of ['paired', 'stacked', 'single']) {
        if (items.offsetWidth <= Math.round(contentRect.width)) break;
        items.dataset.layout = layout;
      }
    };
    const observer = new ResizeObserver(fit);
    observer.observe(panel);
    return () => observer.disconnect();
  }, [kb.stats]);
  return (
    <section className="overview">
      <div className="pipeline">
        {steps.map((step, i) => (
          <div key={step.label} className="pipeline-step">
            {i ? <ArrowRight size={16} className="pipeline-arrow" /> : null}
            <div title={step.hint}>
              {step.value !== undefined ? (
                <div className="pipeline-value num">
                  {step.value.toLocaleString()}
                  {step.more ? '+' : ''}
                </div>
              ) : (
                <div className="pipeline-value pipeline-value-missing">{step.off ? '未开启' : '—'}</div>
              )}
              <div className="pipeline-label">{step.label}</div>
            </div>
          </div>
        ))}
      </div>
      <div className="status-summary">
        <div className="status-items" ref={itemsRef} style={{ '--status-rows': Math.ceil(segments.length / 2) } as CSSProperties}>
          <StatusRing segments={segments} />
          {segments.map((s) => (
            <button key={s.key} className={`status-key status-key-${s.tone}`} disabled={!s.value} title={s.value ? `只看${s.label}的文件` : undefined} onClick={() => onStatus(s.key)}>
              <i />
              {s.label}
              <b className="num">{s.value}</b>
            </button>
          ))}
        </div>
      </div>
    </section>
  );
}

function FolderCard({ node, onOpen }: { node: FolderNode; onOpen: () => void }) {
  const states = folderStates(node).filter((badge) => !node.pendingUploads || badge.tone !== 'success');
  const subfolders = countSubfolders(node);
  const done = node.completed;
  return (
    <button className="folder-card" onClick={onOpen}>
      <div className="folder-card-head">
        <span className="folder-card-icon">
          <Folder size={16} />
        </span>
        <span className="folder-card-title">
          <span className="folder-card-name" title={node.path}>
            {node.name}
          </span>
          <span className="folder-card-sub">
            {subfolders ? `${subfolders} 个子文件夹 · ` : ''}
            {node.documents.toLocaleString()} 个已上传文件{node.pendingUploads > 0 ? ` · ${node.pendingUploads} 个上传未完成` : ''}
          </span>
        </span>
        {states.length ? (
          <span className="folder-card-badges">
            {states.map((b) => (
              <Badge key={b.label} tone={b.tone}>
                {b.busy ? <Spinner size={10} /> : null}
                {b.label}
              </Badge>
            ))}
          </span>
        ) : null}
      </div>
      {done !== undefined ? (
        <div className="folder-card-meter">
          <span>完成</span>
          <span className="meter">
            <span style={{ width: `${node.documents ? Math.round((done / node.documents) * 100) : 0}%` }} />
          </span>
          <span className="num">
            {done}/{node.documents}
          </span>
          {node.chunks !== undefined ? (
            <span className="folder-card-chunks">
              分块 <b className="num">{node.chunks.toLocaleString()}</b>
            </span>
          ) : null}
        </div>
      ) : null}
      {node.file_types ? (
        <div className="folder-card-types">
          {typeGroups(node.file_types).map((g) => (
            <span key={g.key} className="type-group">
              <span className={`type-tile type-${g.key}`}>{g.key.toUpperCase().slice(0, 4)}</span>
              <span>
                {g.label} <span className="num">{g.n}</span>
              </span>
            </span>
          ))}
        </div>
      ) : null}
    </button>
  );
}

/** Many folders side by side: one compact row each, the first ``SUBFOLDER_ROWS`` until the user asks for all. */
function SubfolderList({ title, nodes, onOpen, onHide }: { title: string; nodes: FolderNode[]; onOpen: (path: string) => void; onHide?: () => void }) {
  const [all, setAll] = useState(false);
  const shown = all ? nodes : nodes.slice(0, SUBFOLDER_ROWS);
  const counted = nodes.some((n) => n.completed !== undefined);
  const chunked = nodes.some((n) => n.chunks !== undefined);
  return (
    <section className="subfolders">
      <div className="subfolders-head">
        <span className="subfolders-title">{title}</span>
        <span className="muted">{nodes.length} 个</span>
        <span className="grow" />
        {onHide ? (
          <button className="link-btn" onClick={onHide}>
            收起
          </button>
        ) : null}
      </div>
      <div className="subfolder-rows" role="list">
        <div className="subfolder-row subfolder-row-head" aria-hidden>
          <span>名称</span>
          <span className="cell-r">文件</span>
          <span>{counted ? '完成' : ''}</span>
          <span className="cell-r">{chunked ? '分块' : ''}</span>
          <span>状态</span>
        </div>
        {shown.map((node) => {
          const state = folderState(node);
          const subfolders = countSubfolders(node);
          return (
            <button key={node.path} role="listitem" className="subfolder-row" onClick={() => onOpen(node.path)} title={node.path}>
              <span className="subfolder-name">
                <Folder size={15} />
                <span className="subfolder-name-text">{node.name}</span>
                {subfolders ? <span className="subfolder-sub">{subfolders} 个子文件夹</span> : null}
              </span>
              <span className="cell-r num">{node.documents}{node.pendingUploads > 0 ? ` (+${node.pendingUploads})` : ''}</span>
              <span className="subfolder-meter">
                {node.completed !== undefined ? (
                  <>
                    <span className="meter">
                      <span style={{ width: `${node.documents ? Math.round((node.completed / node.documents) * 100) : 0}%` }} />
                    </span>
                    <span className="num">
                      {node.completed}/{node.documents}
                    </span>
                  </>
                ) : null}
              </span>
              <span className="cell-r num">{node.chunks !== undefined ? node.chunks.toLocaleString() : ''}</span>
              <span className={state && state.tone !== 'success' ? `text-${state.tone}` : 'muted'}>{state ? state.label : '—'}</span>
            </button>
          );
        })}
      </div>
      {nodes.length > SUBFOLDER_ROWS ? (
        <button className="link-btn subfolders-more" onClick={() => setAll(!all)}>
          {all ? '只显示前 ' + SUBFOLDER_ROWS + ' 个' : `显示全部 ${nodes.length} 个`}
        </button>
      ) : null}
    </section>
  );
}

function DocStatus({ doc }: { doc: DocumentItem }) {
  const st = statusOf(doc);
  return (
    <span className="doc-status">
      <Badge tone={st.tone} title={doc.error_message ?? undefined}>
        {st.busy ? <Spinner size={10} /> : null}
        {st.label}
      </Badge>
      {doc.parse_status === 'completed'
        ? enrichItems(doc)
            .filter((e) => e.status !== 'completed')
            .map((e) => (
              <span key={e.key} className={`enrich enrich-${e.tone}`} title={
                e.key === 'summary' && e.status === 'failed' ? doc.summary_error?.trim() || '摘要生成失败'
                  : e.key === 'wiki' ? doc.wiki_error ?? undefined : undefined
              }>
                {e.tone === 'info' ? <Spinner size={10} /> : null}
                {`${e.label} ${ENRICH_LABEL[e.status] ?? e.status}`}
              </span>
            ))
        : null}
    </span>
  );
}

export interface FilesTabProps {
  kb: KnowledgeBase;
  pages: DocumentListCache;
  /** '' is the knowledge base's top level */
  folder: string;
  tree: FolderNode[];
  uploads: UploadState[];
  node: FolderNode | null;
  foldersAvailable: boolean;
  openDoc: string | null;
  onOpenDoc: (id: string | null) => void;
  onSelectFolder: (path: string) => void;
  onChanged: () => void;
  /** bumped from outside (uploads, imports) to reload the list */
  reloadKey: number;
  /** where to open ``openDoc`` (from a search hit's 在目录中打开): its place on the original and its chunk */
  openPlace?: { focus?: Focus; chunkId?: string } | null;
  emptyAction?: ReactNode;
}

export default function FilesTab({ kb, pages: workspacePages, folder, tree, uploads, node, foldersAvailable, openDoc, onOpenDoc, onSelectFolder, onChanged, reloadKey, openPlace, emptyAction }: FilesTabProps) {
  const notify = useToast();
  const confirm = useConfirm();
  const [, refreshView] = useState(0);
  const [failedKey, setFailedKey] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [status, setStatus] = useState<StatusKey | ''>('');
  const [listHidden, setListHidden] = useState(() => window.innerWidth < 1360);
  const [wikiPage, setWikiPage] = useState<string | null>(null);
  const [allFolders, setAllFolders] = useState(false);
  const [acting, setActing] = useState<Set<string>>(() => new Set());
  const deleted = useRef(new Set<string>());
  const requestVersion = useRef(0);
  useEffect(() => setAllFolders(false), [kb.id]);
  const filtering = Boolean(query.trim() || status);
  // a folder shows its own files; a filter looks through the folder and everything below it
  const levelOnly = foldersAvailable && !filtering;
  const scope = documentListKey(kb.id, folder, query, status, levelOnly);
  const [position, setPosition] = useState({ scope, offset: 0, total: 0 });
  if (position.scope !== scope) setPosition({ scope, offset: 0, total: 0 });
  const offset = position.offset;
  const key = JSON.stringify([scope, offset]);
  const listViewport = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (listViewport.current) listViewport.current.scrollTop = 0;
  }, [key]);
  // A filtered enterprise page cannot vouch for any other page, even in the same library.
  const pages = useMemo(() => rpc.enterprise ? new DocumentListCache() : workspacePages, [key, workspacePages]);
  const activeKey = useRef<string | null>(key);
  activeKey.current = key;
  useEffect(() => {
    activeKey.current = key;
    return () => { activeKey.current = null; requestVersion.current++; };
  }, [key]);
  const page = pages.get(key);
  const docs = page?.items ?? (failedKey === key ? [] : null);
  const total = page?.total ?? 0;

  const changed = useRef(onChanged);
  changed.current = onChanged;
  const detail = useRef({ openDoc, onOpenDoc });
  detail.current = { openDoc, onOpenDoc };
  const lastTotal = useRef<number | null>(null);

  const load = useCallback(async () => {
    if (activeKey.current !== key) return;
    const version = ++requestVersion.current;
    try {
      const res = await rpc.call<{ items: DocumentItem[]; total: number }>('docs.list', {
        kb_id: kb.id,
        q: query.trim() || undefined,
        status: status || undefined,
        folder: folder || undefined,
        recursive: levelOnly ? false : undefined,
        limit: LIST_LIMIT,
        offset,
        include_summary: false,
      });
      if (activeKey.current !== key || version !== requestVersion.current) return;
      const items = res.items.filter((d) => !deleted.current.has(d.id));
      const visibleTotal = Math.max(0, res.total - res.items.length + items.length);
      if (offset > 0 && offset >= visibleTotal) {
        pages.forget(key);
        setPosition({ scope, offset: Math.max(0, Math.ceil(visibleTotal / LIST_LIMIT) - 1) * LIST_LIMIT, total: visibleTotal });
        return;
      }
      const opened = detail.current.openDoc;
      if (rpc.enterprise && !filtering && !offset && opened && res.total <= res.items.length &&
          pages.get(key)?.items.some((item) => item.id === opened) && !items.some((item) => item.id === opened)) {
        detail.current.onOpenDoc(null);
      }
      pages.set(key, { items, total: visibleTotal });
      setFailedKey(null);
      refreshView((n) => n + 1);
      if (!filtering) {
        if (lastTotal.current !== null && lastTotal.current !== res.total) changed.current();
        lastTotal.current = res.total;
      }
    } catch (err) {
      if (activeKey.current !== key || version !== requestVersion.current) return;
      if (rpc.enterprise || accessDenied(err)) pages.forget(key);
      if (rpc.enterprise && accessDenied(err) && detail.current.openDoc) {
        detail.current.onOpenDoc(null);
        changed.current();
      }
      setFailedKey(key);
      notify(errorText(err), true);
    }
  }, [kb.id, scope, offset, key, pages, query, status, folder, levelOnly, filtering, notify]);

  useEffect(() => {
    lastTotal.current = null;
  }, [folder, levelOnly]);

  const busy = (docs ?? []).some((d) => statusOf(d).busy || enrichBusy(d));
  const refresh = usePolling(load, busy || kb.stats.processing ? 3000 : 10000);
  const lastReload = useRef(reloadKey);
  useEffect(() => {
    if (lastReload.current !== reloadKey) refresh();
    lastReload.current = reloadKey;
  }, [reloadKey, refresh]);

  const act = async (method: string, doc: DocumentItem, done: string) => {
    if (acting.has(doc.id)) return;
    setActing((ids) => new Set(ids).add(doc.id));
    try {
      await rpc.call(method, { doc_id: doc.id });
      if (method === 'docs.delete') {
        deleted.current.add(doc.id);
        requestVersion.current++;
        pages.removeDocument(doc.id);
        refreshView((n) => n + 1);
      }
      notify(done);
      void load();
      onChanged();
      if (method === 'docs.delete') {
        if (openDoc === doc.id) onOpenDoc(null);
        // some backends (WeKnora) delete in the background: refresh the counts again once it has finished
        for (const ms of [2000, 6000]) window.setTimeout(() => (void load(), changed.current()), ms);
      }
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      setActing((ids) => { const next = new Set(ids); next.delete(doc.id); return next; });
    }
  };

  const atRoot = !folder;
  const children = atRoot ? tree : node?.children ?? [];
  const cards = atRoot ? tree.slice(0, HOME_CARDS) : children;
  const listed = !atRoot && children.length > SUBFOLDER_CARDS;
  const showQuestions = has(kb, 'questions');
  const documentIds = new Set(docs?.map((doc) => doc.id));
  const transfers = offset ? [] : uploads.filter((u) => !u.error && !status && !documentIds.has(u.docId ?? '')
    && (!foldersAvailable || (filtering ? !folder || u.folder === folder || u.folder.startsWith(folder + '/') : u.folder === folder))
    && u.fileName.toLowerCase().includes(query.trim().toLowerCase()));
  const canUpload = has(kb, 'ingest.file');
  const empty = kb.stats.documents === 0 && page?.items.length === 0 && atRoot && !filtering && !tree.length && !transfers.length;
  const path = ancestors(folder);

  const filters = (
    <div className="list-filters">
      <label className="filter-input">
        <Search size={13} />
        <input placeholder="按标题筛选" value={query} onChange={(e) => setQuery(e.target.value)} />
      </label>
      <select className="select filter-select" value={status} onChange={(e) => setStatus(e.target.value as StatusKey | '')} aria-label="状态">
        {STATUS_OPTIONS.map(([value, label]) => (
          <option key={value} value={value}>
            {label}
          </option>
        ))}
      </select>
    </div>
  );

  const crumbs = (
    <nav className="crumbs" aria-label="位置">
      <button onClick={() => onSelectFolder('')}>{kb.name}</button>
      {path.map((p) => (
        <span key={p} className="crumb">
          <ChevronRight size={13} />
          {p === folder ? <b>{folderName(p)}</b> : <button onClick={() => onSelectFolder(p)}>{folderName(p)}</button>}
        </span>
      ))}
    </nav>
  );

  const countText = docs === null ? '' : filtering ? `${total} 个文件符合条件` : `${total} 个文件`;
  const clearFilter = filtering ? (
    <button
      className="link-btn"
      onClick={() => {
        setQuery('');
        setStatus('');
      }}
    >
      清除筛选
    </button>
  ) : null;
  const scopeNote = filtering && foldersAvailable ? <span className="list-note">{folder ? '含子文件夹' : '全部文件夹'}</span> : null;

  const rowsOf = (list: DocumentItem[]) =>
    list.map((doc) => {
      const { parse, summary } = documentErrors(doc, 'list');
      const message = parse ?? summary;
      const where = filtering ? relativeFolder(doc.folder_path, folder) : '';
      return (
        <tr key={doc.id} className={openDoc === doc.id ? 'row-active' : ''} onClick={() => onOpenDoc(doc.id)}>
          <td>
            <div className="doc-name">
              <TypeTag type={typeTag(doc)} />
              <span className="doc-title" title={doc.title}>
                {doc.title}
              </span>
              <span className="doc-size muted">
                {doc.source_type === 'url' ? doc.source_url : doc.file_size ? formatBytes(doc.file_size) : ''}
              </span>
            </div>
            {where ? <div className="doc-path">{where}</div> : null}
            {message ? (
              <div className="doc-error" title={message}>
                {parse && doc.error_code ? <code>{doc.error_code}</code> : null}
                <span>{message}</span>
              </div>
            ) : null}
          </td>
          <td>
            <DocStatus doc={doc} />
          </td>
          <td className="num cell-r" data-label="分块">{doc.chunk_count || '—'}</td>
          {showQuestions ? <td className="num cell-r" data-label="问题">{doc.question_count || '—'}</td> : null}
          <td className="muted cell-r num">{formatTime(doc.processed_at ?? doc.created_at)}</td>
          <td onClick={(e) => e.stopPropagation()}>
            <div className="row-actions">
              {has(kb, 'documents.reprocess') && doc.can_update !== false ? (
                <button className="icon-btn" disabled={acting.has(doc.id)} title="重新解析" onClick={() => void act('docs.reprocess', doc, '已重新排队')}>
                  <RotateCcw size={14} />
                </button>
              ) : null}
              {has(kb, 'documents.delete') && doc.can_delete !== false ? (
                <button
                  className="icon-btn"
                  title="删除"
                  disabled={acting.has(doc.id)}
                  onClick={async () => {
                    if (await confirm({ title: '删除文件', message: `删除「${doc.title}」？删除后不可恢复。` })) void act('docs.delete', doc, '已删除');
                  }}
                >
                  {acting.has(doc.id) ? <Spinner size={14} /> : <Trash2 size={14} />}
                </button>
              ) : null}
            </div>
          </td>
        </tr>
      );
    });

  const table = (list: DocumentItem[]) => (
    <table className="table files-table">
      <colgroup>
        <col />
        <col className="files-col-status" />
        <col className="files-col-count" />
        {showQuestions ? <col className="files-col-count" /> : null}
        <col className="files-col-updated" />
        <col className="files-col-actions" />
      </colgroup>
      <thead>
        <tr>
          <th>名称</th>
          <th>状态</th>
          <th className="cell-r">分块</th>
          {showQuestions ? <th className="cell-r">问题</th> : null}
          <th className="cell-r">更新</th>
          <th aria-label="操作" />
        </tr>
      </thead>
      <tbody>
        {transfers.map((u) => (
          <tr key={`upload-${u.id}`}>
            <td><div className="doc-name"><TypeTag type={uploadTypeTag(u.fileName)} /><span className="doc-title">{u.fileName}</span></div></td>
            <td><Badge tone="info">{u.done ? '已上传' : u.waiting ? '待上传' : '上传中'}</Badge></td>
            <td colSpan={showQuestions ? 4 : 3} />
          </tr>
        ))}
        {rowsOf(list)}
      </tbody>
    </table>
  );

  const pagerTotal = docs === null ? position.total : total;
  const pager = (
    <FilePager offset={offset} total={pagerTotal} shown={docs?.length}
      onChange={(nextOffset) => setPosition({ scope, offset: nextOffset, total: pagerTotal })} />
  );

  const listBody =
    transfers.length ? <div className="files-table-scroll">{table(docs ?? [])}</div> : docs === null ? (
      <div className="empty">
        <Spinner size={18} />
      </div>
    ) : failedKey === key && !page ? (
      <Empty title="文档列表加载失败" action={<button className="link-btn" onClick={refresh}>重新加载</button>} />
    ) : docs.length === 0 ? (
      filtering ? (
        <Empty title="没有符合条件的文件" hint={folder ? '筛选范围包括这个文件夹的子文件夹。' : undefined} />
      ) : children.length ? (
        <div className="list-empty muted">{atRoot ? '根目录下没有文件，文件都在上面的文件夹里。' : '这一层没有文件，文件都在子文件夹里。'}</div>
      ) : (
        <Empty icon={<FileText size={32} />} title={canUpload ? '这里还没有文件' : '暂无可读文件'}
          hint={canUpload ? '用右上角的「上传」添加文件，或者把文件拖到页面上。' : undefined} />
      )
    ) : (
      <div className="files-table-scroll">{table(docs)}</div>
    );

  if (openDoc) {
    return (
      <div className="files-open">
        <div className="list-head">
          <button className="icon-btn" title={listHidden ? '展开文件列表' : '收起文件列表'} onClick={() => setListHidden(!listHidden)}>
            {listHidden ? <PanelLeftOpen size={16} /> : <PanelLeftClose size={16} />}
          </button>
          {crumbs}
          <span className="muted">{countText}</span>
          {scopeNote}
          <span className="grow" />
          {clearFilter}
          {filters}
        </div>
      <div className={`files-split ${listHidden ? 'files-split-hidden' : ''}`}>
        {listHidden ? null : (
          <div className="file-list">
            <div className="file-list-body" key={key}>
              {(docs ?? []).map((doc) => (
                <button key={doc.id} className={`file-item ${openDoc === doc.id ? 'file-item-active' : ''}`} onClick={() => onOpenDoc(doc.id)}>
                  <TypeTag type={typeTag(doc)} />
                  <span className="file-item-text">
                    <span className="file-item-name" title={doc.title}>
                      {doc.title}
                    </span>
                    <span className="file-item-sub">
                      {doc.parse_status === 'completed' ? (
                        <>
                          {doc.chunk_count} 分块{showQuestions ? ` · ${doc.question_count} 问` : ''}
                          {doc.summary_status === 'failed' ? (
                            <span className="text-danger" title={doc.summary_error?.trim() || '摘要生成失败'}> · 摘要失败</span>
                          ) : null}
                        </>
                      ) : (
                        <span className={`text-${statusOf(doc).tone}`}>{statusOf(doc).label}</span>
                      )}
                    </span>
                  </span>
                </button>
              ))}
            </div>
            {pager}
          </div>
        )}
        <DocDrawer
          key={openDoc}
          mode="card"
          docId={openDoc}
          listedDoc={docs?.find((item) => item.id === openDoc)}
          onUnavailable={() => {
            requestVersion.current++;
            pages.removeDocument(openDoc);
            onOpenDoc(null);
            onChanged();
          }}
          features={kb.features}
          focus={openPlace?.focus}
          pickChunk={openPlace?.chunkId}
          onClose={() => onOpenDoc(null)}
          onDeleted={(id) => {
            deleted.current.add(id);
            requestVersion.current++;
            pages.removeDocument(id);
            refreshView((n) => n + 1);
          }}
          onChanged={() => {
            void load();
            onChanged();
          }}
          onOpenWiki={setWikiPage}
        />
        {wikiPage ? (
          <WikiPageDrawer kbId={kb.id} slug={wikiPage} canEdit={has(kb, 'wiki.write')} features={kb.features} onClose={() => setWikiPage(null)} />
        ) : null}
      </div>
      </div>
    );
  }

  const failures = failureSummary(docs ?? []);
  return (
    <div className="files-layout">
      {empty ? (
        <div className="files-empty">
          <Empty icon={canUpload ? <Upload size={28} /> : <FileText size={28} />}
            title={canUpload ? '还没有文档' : '暂无可读文档'} action={canUpload ? emptyAction : undefined} />
        </div>
      ) : (
        <div className="files" ref={listViewport}>
          {atRoot ? (
            <Overview
              kb={kb}
              onStatus={(s) => {
                setStatus(s);
                setQuery('');
              }}
            />
          ) : (
            <div className="list-head">
              {crumbs}
              <span className="muted">{filtering ? countText : node ? `${node.documents} 个文件` : ''}</span>
              {scopeNote}
              <span className="grow" />
              {clearFilter}
              {filters}
            </div>
          )}
          {!filtering && listed ? <SubfolderList key={folder} title="子文件夹" nodes={children} onOpen={onSelectFolder} /> : null}
          {!filtering && !listed && !(atRoot && allFolders) && cards.length ? (
            <div className="folder-cards" style={{ '--cols': atRoot ? HOME_CARDS : Math.max(HOME_CARDS, cards.length) } as CSSProperties}>
              {cards.map((c) => (
                <FolderCard key={c.path} node={c} onOpen={() => onSelectFolder(c.path)} />
              ))}
            </div>
          ) : null}
          {!filtering && atRoot && tree.length > HOME_CARDS ? (
            allFolders ? (
              <SubfolderList title="全部文件夹" nodes={tree} onOpen={onSelectFolder} onHide={() => setAllFolders(false)} />
            ) : (
              <div className="folder-cards-foot muted">
                共 {tree.length} 个文件夹，上面是前 {HOME_CARDS} 个
                <button className="link-btn" onClick={() => setAllFolders(true)}>
                  查看全部
                </button>
              </div>
            )
          ) : null}
          {atRoot ? (
            <div className="list-head list-head-files">
              <span className="muted">{countText}</span>
              {scopeNote}
              <span className="grow" />
              {clearFilter}
              {filters}
            </div>
          ) : !filtering && children.length && docs?.length ? (
            // a folder with subfolders: the table below holds only this level
            <div className="list-sub muted">这一层 {total} 个文件</div>
          ) : null}
          {failures ? (
            <div className="error-box files-error-banner" role="alert">
              <AlertCircle size={18} aria-hidden="true" />
              <div className="grow">
                <strong>
                  {[
                    failures.parseCount ? `${failures.parseCount} 篇文档解析/向量化失败` : '',
                    failures.summaryCount ? `${failures.summaryCount} 篇文档摘要生成失败` : '',
                  ].filter(Boolean).join('，')}
                </strong>
                <div className="doc-upstream-error">{failures.message}</div>
              </div>
              <div className="files-error-actions">
                <Button size="sm" title={failures.example.title} onClick={() => onOpenDoc(failures.example.id)}>查看详情</Button>
                {failures.parseCount && status !== 'failed' ? (
                  <Button size="sm" onClick={() => setStatus('failed')}>只看解析失败</Button>
                ) : null}
              </div>
            </div>
          ) : null}
          {listBody}
        </div>
      )}
      {!empty && pager}
    </div>
  );
}
