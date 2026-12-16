import { BookOpen, ChevronRight, Network, Pencil, RefreshCw, Search, Trash2, X } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import DocDrawer from './DocDrawer';
import { formatTime } from './format';
import { rpc } from './rpc';
import { usePolling } from './usePolling';
import { wikiRequests } from './wikiRefresh';
import WikiGraphView from './WikiGraph';
import { errorText, useToast } from './toast';
import type { KnowledgeBase, WikiPage, WikiPageItem, WikiPageType, WikiRef, WikiStatus } from './types';
import { has } from './backend';
import { Badge, Button, Empty, Field, Modal, Spinner, useConfirm } from './ui';
import {
  appendPages,
  contentStartsWith,
  fileExt,
  firstPage,
  folderLabel,
  hasMore,
  MAX_PAGE_LIMIT,
  PAGE_SIZE,
  progressLabel,
  toggleHidden,
  totalPages,
  wikiPhase,
} from './wikiView';

const TYPE_LABEL: Record<WikiPageType, string> = { index: '索引', summary: '文档', entity: '实体', concept: '概念' };
const TYPE_TONE: Record<WikiPageType, 'neutral' | 'info' | 'success' | 'warning'> = {
  index: 'neutral',
  summary: 'warning',
  entity: 'info',
  concept: 'success',
};
const DOC_STATUS: Record<string, string> = { none: '未处理' };
const LINK_RE = /\[\[([^[\]|\n]+?)(?:\|([^[\]\n]+?))?\]\]/g;
const plain = (text: string) => text.replace(LINK_RE, (_, slug: string, label?: string) => label ?? slug);

function WikiMarkdown({ text, onLink }: { text: string; onLink: (slug: string) => void }) {
  const md = text.replace(LINK_RE, (_, slug: string, label?: string) => `[${label ?? slug}](#wiki:${encodeURIComponent(slug.trim())})`);
  return (
    <div className="markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ href, children }) =>
            href?.startsWith('#wiki:') ? (
              <a
                className="wiki-link"
                href={href}
                onClick={(e) => {
                  e.preventDefault();
                  onLink(decodeURIComponent(href.slice(6)));
                }}
              >
                {children}
              </a>
            ) : (
              <a href={href} target="_blank" rel="noreferrer">
                {children}
              </a>
            ),
          img: ({ alt }) => <span className="img-ph">[图片{alt ? `：${alt}` : ''}]</span>,
        }}
      >
        {md}
      </ReactMarkdown>
    </div>
  );
}

function PageView({
  kbId,
  slug,
  onOpen,
  onDoc,
  onChanged,
  canEdit = true,
}: {
  kbId: string;
  slug: string;
  onOpen: (slug: string) => void;
  onDoc: (docId: string) => void;
  onChanged?: () => void;
  canEdit?: boolean;
}) {
  const notify = useToast();
  const confirm = useConfirm();
  const [page, setPage] = useState<WikiPage | null>(null);
  const [missing, setMissing] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState({ title: '', summary: '', content: '' });
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setMissing(false);
      setPage(await rpc.call<WikiPage>('wiki.page', { kb_id: kbId, slug }));
    } catch (err) {
      setPage(null);
      setMissing(true);
      notify(errorText(err), true);
    }
  }, [kbId, slug, notify]);

  useEffect(() => {
    setEditing(false);
    void load();
  }, [load]);

  if (missing) return <Empty title="页面不存在" hint={slug} />;
  if (!page) {
    return (
      <div className="empty">
        <Spinner size={18} />
      </div>
    );
  }

  const save = async () => {
    setBusy(true);
    try {
      setPage(await rpc.call<WikiPage>('wiki.edit', { kb_id: kbId, slug, ...draft }));
      setEditing(false);
      notify('已保存');
      onChanged?.();
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (!(await confirm({ title: '删除 Wiki 页面', message: `删除「${page.title}」？之后重建 Wiki 时可能会重新生成。` }))) return;
    try {
      await rpc.call('wiki.delete', { kb_id: kbId, slug });
      notify('已删除');
      onChanged?.();
      setMissing(true);
    } catch (err) {
      notify(errorText(err), true);
    }
  };

  if (editing) {
    return (
      <div className="wiki-page">
        <div className="wiki-page-head">
          <div className="wiki-page-title">编辑页面</div>
        </div>
        <Field label="标题">
          <input className="input" value={draft.title} onChange={(e) => setDraft({ ...draft, title: e.target.value })} />
        </Field>
        <Field label="一句话摘要">
          <input className="input" value={draft.summary} onChange={(e) => setDraft({ ...draft, summary: e.target.value })} />
        </Field>
        <Field label="正文（Markdown，[[slug|文字]] 是页面链接）">
          <textarea className="textarea mono" style={{ minHeight: 360 }} value={draft.content} onChange={(e) => setDraft({ ...draft, content: e.target.value })} />
        </Field>
        <div className="wiki-edit-actions">
          <Button onClick={() => setEditing(false)}>取消</Button>
          <Button variant="primary" disabled={busy || !draft.title.trim()} onClick={save}>
            {busy ? <Spinner /> : null}保存
          </Button>
        </div>
      </div>
    );
  }

  const links = (label: string, refs: WikiRef[]) => (
    <div>
      <div className="wiki-sec-label">
        {label}（{refs.length}）
      </div>
      <div className="wiki-chips">
        {refs.map((r) => (
          <button key={r.slug} className={`wiki-chip ${r.page_type ? `wiki-chip-${r.page_type}` : ''}`} onClick={() => onOpen(r.slug)}>
            <i />
            {r.title}
          </button>
        ))}
      </div>
    </div>
  );

  return (
    <div className="wiki-page">
      <div className="wiki-page-head">
        <div style={{ minWidth: 0 }}>
          <div className="wiki-page-title">
            <Badge tone={TYPE_TONE[page.page_type]}>{TYPE_LABEL[page.page_type]}</Badge>
            <span>{page.title}</span>
          </div>
          <div className="drawer-meta">
            <code>{page.slug}</code>
            {page.version ? <span>v{page.version}</span> : null}
            <span>{page.last_edit_source === 'user' ? '人工编辑' : '自动生成'}</span>
            <span>更新于 {formatTime(page.updated_at)}</span>
            {page.aliases.length ? <span>别名：{page.aliases.join('、')}</span> : null}
          </div>
        </div>
        {canEdit ? (
          <div className="row-inline">
            <Button
              size="sm"
              icon={<Pencil size={13} />}
              onClick={() => {
                setDraft({ title: page.title, summary: page.summary, content: page.content });
                setEditing(true);
              }}
            >
              编辑
            </Button>
            <Button size="sm" variant="danger" icon={<Trash2 size={13} />} onClick={remove}>
              删除
            </Button>
          </div>
        ) : null}
      </div>
      {page.summary && !contentStartsWith(page.content, page.summary) ? <p className="wiki-lead">{plain(page.summary)}</p> : null}
      <WikiMarkdown text={page.content} onLink={onOpen} />
      <div className="wiki-links">
        {links('链接到', page.links_to)}
        {links('被链接自', page.linked_from)}
      </div>
      <div className="wiki-sec-label">来源文档（{page.sources.length}）</div>
      {page.sources.length ? (
        <div className="wiki-sources">
          {page.sources.map((d) => {
            const ext = fileExt(d.file_name);
            const folder = folderLabel(d.folder_path);
            return (
              <button key={d.id} className="wiki-source" onClick={() => onDoc(d.id)}>
                <span className={`type-tag ${ext ? `type-${ext}` : ''}`}>{(ext ?? 'file').toUpperCase().slice(0, 4)}</span>
                <span className="wiki-source-name">
                  <span>{d.title || d.file_name || d.id}</span>
                  {folder ? <span className="wiki-source-path">{folder}</span> : null}
                </span>
                <ChevronRight size={15} />
              </button>
            );
          })}
        </div>
      ) : null}
      {page.revisions.length ? (
        <details className="wiki-revisions">
          <summary>修订记录（{page.revisions.length}）</summary>
          {page.revisions.map((r) => (
            <div key={r.version} className="field-hint">
              v{r.version} · {r.edit_source === 'user' ? '人工' : '自动'} · {formatTime(r.created_at)} · {r.chars} 字 · {r.summary}
            </div>
          ))}
        </details>
      ) : null}
    </div>
  );
}

export function WikiPageDrawer({
  kbId,
  slug,
  onClose,
  canEdit = true,
  features,
  onOpenDoc,
}: {
  kbId: string;
  slug: string;
  onClose: () => void;
  canEdit?: boolean;
  features?: string[];
  /** a source document, opened where it sits in the directory tree */
  onOpenDoc?: (docId: string) => void;
}) {
  const [current, setCurrent] = useState(slug);
  const [doc, setDoc] = useState<string | null>(null);
  return (
    <>
      <div className="drawer-mask" onClick={onClose} />
      <aside className="drawer" aria-label="Wiki 页面">
        <div className="drawer-head" style={{ display: 'flex', justifyContent: 'flex-end' }}>
          <button className="icon-btn" onClick={onClose} aria-label="关闭">
            <X size={16} />
          </button>
        </div>
        <div className="drawer-body">
          <PageView kbId={kbId} slug={current} onOpen={setCurrent} onDoc={onOpenDoc ? (id) => (onClose(), onOpenDoc(id)) : setDoc} canEdit={canEdit} />
        </div>
      </aside>
      {doc ? <DocDrawer docId={doc} features={features} onClose={() => setDoc(null)} onChanged={() => undefined} /> : null}
    </>
  );
}

/** 「失败 N」 and, on click, the failed documents with their errors */
function WikiFailures({
  count,
  errors,
  onOpenDoc,
}: {
  count: number;
  errors: WikiStatus['errors'];
  onOpenDoc?: (docId: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return undefined;
    const close = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && setOpen(false);
    const esc = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      setOpen(false);
      ref.current?.querySelector('button')?.focus();
    };
    document.addEventListener('mousedown', close);
    document.addEventListener('keydown', esc);
    return () => {
      document.removeEventListener('mousedown', close);
      document.removeEventListener('keydown', esc);
    };
  }, [open]);
  if (!errors.length) return <span className="badge badge-danger">失败 {count}</span>;
  return (
    <div className="wiki-failed" ref={ref}>
      <button type="button" className="badge badge-danger wiki-failed-pill" aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen(!open)}>
        失败 {count}
      </button>
      {open ? (
        <div className="wiki-failed-panel" role="dialog" aria-label="生成失败的文档">
          {errors.map((e) => (
            <div key={e.id} className="wiki-failed-item">
              {onOpenDoc ? (
                <button
                  type="button"
                  className="wiki-failed-title"
                  title="在目录中打开"
                  onClick={() => {
                    setOpen(false);
                    onOpenDoc(e.id);
                  }}
                >
                  {e.title}
                </button>
              ) : (
                <div className="wiki-failed-title">{e.title}</div>
              )}
              {e.wiki_error ? <div className="wiki-failed-error">{e.wiki_error}</div> : null}
            </div>
          ))}
          {count > errors.length ? <div className="wiki-failed-more">另有 {count - errors.length} 篇</div> : null}
        </div>
      ) : null}
    </div>
  );
}

type Filter = 'all' | WikiPageType;
const TYPE_PILLS: Filter[] = ['all', 'summary', 'entity', 'concept'];
type PageList = { items: WikiPageItem[]; total?: number };

// The tab remounts on every visit; the last status and first list page per knowledge base let a
// revisit draw the right state at once while they refresh.
const statusCache = new Map<string, WikiStatus>();
const listCache = new Map<string, { items: WikiPageItem[]; more: boolean }>();
const listKey = (kbId: string, filter: Filter) => `${kbId}|${filter}`;

/** Drop what was kept for a knowledge base (its settings changed: Wiki may have been switched on or off). */
export function forgetWiki(kbId: string) {
  statusCache.delete(kbId);
  for (const key of [...listCache.keys()]) if (key.startsWith(`${kbId}|`)) listCache.delete(key);
}

export default function WikiTab({
  kb,
  onOpenSettings,
  onOpenDoc,
  initialSlug,
}: {
  kb: KnowledgeBase;
  onOpenSettings: () => void;
  /** a source document, opened where it sits in the directory tree */
  onOpenDoc?: (docId: string) => void;
  /** a page to open in the page view, whether or not the list holds it */
  initialSlug?: string;
}) {
  const canEdit = has(kb, 'wiki.write');
  const notify = useToast();
  const confirm = useConfirm();
  const cached = listCache.get(listKey(kb.id, 'all'));
  const [status, setStatus] = useState<WikiStatus | null>(() => statusCache.get(kb.id) ?? null);
  const [statusFailed, setStatusFailed] = useState(false);
  const [pages, setPages] = useState<WikiPageItem[] | null>(() => cached?.items ?? null);
  const [more, setMore] = useState(() => cached?.more ?? false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [filter, setFilter] = useState<Filter>('all');
  const [hidden, setHidden] = useState<Set<WikiPageType>>(() => new Set());
  const [q, setQ] = useState('');
  const [query, setQuery] = useState('');
  const [current, setCurrent] = useState<string | null>(() => initialSlug || cached?.items[0]?.slug || null);
  const [view, setView] = useState<'page' | 'graph'>('page');
  const [doc, setDoc] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const [showProgress, setShowProgress] = useState(false);
  // what the list holds and for which filter, so a refresh keeps the pages 加载更多 added
  const listed = useRef<{ key: string; items: WikiPageItem[] }>({ key: cached ? `${kb.id}|all|` : '', items: cached?.items ?? [] });
  const requests = useRef(wikiRequests());
  const loadingPage = useRef<string | null>(null);
  requests.current.select(`${kb.id}|${filter}|${q.trim()}`);

  // Wait for typing to settle before starting the one polling loop for this view.
  useEffect(() => {
    if (query === q) return;
    const timer = window.setTimeout(() => setQuery(q), 250);
    return () => window.clearTimeout(timer);
  }, [q, query]);

  const listPages = useCallback(
    (offset: number, limit: number) =>
      rpc.call<PageList>('wiki.pages', { kb_id: kb.id, type: filter === 'all' ? undefined : filter, q: query.trim() || undefined, limit, offset }),
    [kb.id, filter, query],
  );

  const showList = (key: string, items: WikiPageItem[], next: boolean) => {
    listed.current = { key, items };
    setPages(items);
    setMore(next);
  };

  const load = useCallback(async () => {
    const key = `${kb.id}|${filter}|${query.trim()}`;
    if (!requests.current.selected(key) || loadingPage.current === key) return;
    const isCurrent = requests.current.begin(key);
    const kept = listed.current.key === key ? listed.current.items : [];
    const limit = Math.min(MAX_PAGE_LIMIT, Math.max(PAGE_SIZE, kept.length));
    const [st, list] = await Promise.allSettled([rpc.call<WikiStatus>('wiki.status', { kb_id: kb.id }), listPages(0, limit)]);
    if (!isCurrent()) return;
    if (st.status === 'fulfilled') {
      if (!rpc.enterprise) statusCache.set(kb.id, st.value);
      setStatus(st.value);
    }
    setStatusFailed(st.status === 'rejected');
    const keep = rpc.enterprise || query.trim() ? null : listKey(kb.id, filter);
    if (list.status === 'fulfilled') {
      const items = appendPages(list.value.items, kept.length > limit ? kept.slice(limit) : []);
      const next = hasMore(items.length, list.value.total, list.value.items.length, limit);
      showList(key, items, next);
      if (keep) listCache.set(keep, firstPage(items, next));
      setCurrent((cur) => cur ?? items[0]?.slug ?? null);
    } else {
      setPages((cur) => cur ?? []);
      if (keep && st.status === 'fulfilled' && !st.value.enabled) listCache.set(keep, { items: [], more: false });
    }
    // with Wiki off a backend may refuse to list pages; the "not enabled" state below says enough
    const failed = st.status === 'rejected' ? st.reason : list.status === 'rejected' && st.value.enabled ? list.reason : null;
    if (failed) notify(errorText(failed), true);
  }, [kb.id, filter, query, listPages, notify]);

  useEffect(() => () => requests.current.invalidate(), []);

  const loadMore = async () => {
    const { key, items } = listed.current;
    if (loadingMore || !requests.current.selected(key)) return;
    loadingPage.current = key;
    const isCurrent = requests.current.begin(key);
    setLoadingMore(true);
    try {
      const res = await listPages(items.length, PAGE_SIZE);
      if (!isCurrent()) return;
      const next = appendPages(listed.current.items, res.items);
      showList(key, next, hasMore(next.length, res.total, res.items.length, PAGE_SIZE));
    } catch (err) {
      if (isCurrent()) notify(errorText(err), true);
    } finally {
      loadingPage.current = null;
      setLoadingMore(false);
    }
  };

  useEffect(() => {
    if (!initialSlug) return;
    setCurrent(initialSlug);
    setView('page');
  }, [initialSlug]);

  const pickFilter = (next: Filter) => {
    setFilter(next);
    const hit = q.trim() ? undefined : listCache.get(listKey(kb.id, next));
    if (hit) showList(`${kb.id}|${next}|`, hit.items, hit.more);
  };

  const active = !!status && (status.pending_jobs > 0 || (status.documents.processing ?? 0) > 0 || (status.documents.pending ?? 0) > 0);
  usePolling(load, active ? 4000 : 15000, query === q);

  const rebuild = async (reset: boolean) => {
    if (reset && !(await confirm({ title: '清空重建 Wiki', message: '清空现有 Wiki 页面（包括人工编辑）后，按全部文档重新生成？', confirmLabel: '清空重建' }))) return;
    setWorking(true);
    try {
      const res = await rpc.call<{ queued: number }>('wiki.rebuild', { kb_id: kb.id, reset });
      notify(`已排队 ${res.queued} 篇文档`);
      void load();
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      setWorking(false);
    }
  };

  const phase = wikiPhase(status, pages, statusFailed);
  if (phase === 'loading') {
    return (
      <div className="empty">
        <Spinner size={18} />
      </div>
    );
  }
  if (phase === 'off') {
    return (
      <Empty
        icon={<BookOpen size={36} />}
        title="这个知识库还没有开启 Wiki"
        hint="开启后，大模型会把文档整理成相互链接的实体、概念和文档摘要页，agent 可以按主题浏览和跨文档综合。"
        action={has(kb, 'kbs.write') && (
          <Button variant="primary" onClick={onOpenSettings}>
            去设置里开启
          </Button>
        )}
      />
    );
  }

  const counts = status?.pages ?? {};
  const progress = progressLabel(status);
  const otherDocs = status ? Object.entries(status.documents).filter(([k, n]) => n && !['completed', 'processing', 'pending', 'failed'].includes(k)) : [];
  // the backends list only the latest few failures
  const failed = status ? Math.max(status.documents.failed ?? 0, status.errors.length) : 0;
  const graph = view === 'graph';
  return (
    <div>
      <div className="wiki-bar">
        <div className="wiki-bar-stats">
          <div className="wiki-types" role="group" aria-label={graph ? '显示的类型' : '按类型筛选'}>
            {TYPE_PILLS.map((t) => {
              const on = graph ? (t === 'all' ? hidden.size === 0 : hidden.size > 0 && !hidden.has(t)) : filter === t;
              const off = graph && t !== 'all' && hidden.has(t);
              return (
                <button
                  key={t}
                  className={`wiki-type-pill ${on ? 'wiki-type-pill-on' : ''} ${off ? 'wiki-type-pill-off' : ''}`}
                  aria-pressed={on}
                  onClick={() => (graph ? setHidden((cur) => toggleHidden(cur, t)) : pickFilter(t))}
                >
                  {t === 'all' ? null : <i className={`wiki-type-dot-${t}`} />}
                  {t === 'all' ? '全部' : TYPE_LABEL[t]}
                  <em>{t === 'all' ? totalPages(counts) : counts[t] ?? 0}</em>
                </button>
              );
            })}
          </div>
          {progress ? (
            <button className="link-btn" onClick={() => setShowProgress(true)} aria-label="查看 Wiki 任务">
              <Badge tone="info"><Spinner size={10} />{progress}</Badge>
            </button>
          ) : null}
          {failed && status ? <WikiFailures count={failed} errors={status.errors} onOpenDoc={onOpenDoc} /> : null}
          {otherDocs.map(([k, n]) => (
            <Badge key={k} tone="info">
              {DOC_STATUS[k] ?? k} {n} 篇
            </Badge>
          ))}
          {status && !status.enabled ? <Badge tone="warning">Wiki 已关闭，新文档不再生成</Badge> : null}
        </div>
        <div className="row-inline">
          <div className="wiki-switch" role="tablist">
            <button role="tab" aria-selected={!graph} className={graph ? '' : 'wiki-switch-on'} onClick={() => setView('page')}>
              <BookOpen size={13} />
              页面
            </button>
            <button role="tab" aria-selected={graph} className={graph ? 'wiki-switch-on' : ''} onClick={() => setView('graph')}>
              <Network size={13} />
              图谱
            </button>
          </div>
          {canEdit ? (
            <>
              <Button size="sm" icon={<RefreshCw size={13} />} disabled={working || !status?.enabled} onClick={() => void rebuild(false)}>
                重建
              </Button>
              <Button size="sm" variant="ghost" disabled={working || !status?.enabled} onClick={() => void rebuild(true)}>
                清空重建
              </Button>
            </>
          ) : null}
        </div>
      </div>
      {graph ? (
        <WikiGraphView
          kbId={kb.id}
          hidden={hidden}
          onHiddenChange={setHidden}
          onOpen={(slug) => {
            setCurrent(slug);
            setView('page');
          }}
          onDoc={onOpenDoc}
        />
      ) : (
        <div className="wiki">
          <aside className="wiki-side">
            <div className="search-box" style={{ width: '100%', margin: '0 0 8px' }}>
              <Search size={14} />
              <input className="input" placeholder="按标题、摘要、别名筛选" value={q} onChange={(e) => setQ(e.target.value)} />
            </div>
            <div className="wiki-list">
              {pages === null ? (
                <Spinner />
              ) : pages.length === 0 ? (
                <div className="muted" style={{ padding: 8 }}>
                  {active ? '正在生成…' : '没有页面'}
                </div>
              ) : (
                <>
                  {pages.map((p) => (
                    <button key={p.slug} className={`wiki-item ${p.slug === current ? 'wiki-item-active' : ''}`} onClick={() => setCurrent(p.slug)}>
                      <div className="wiki-item-title">
                        <Badge tone={TYPE_TONE[p.page_type]}>{TYPE_LABEL[p.page_type]}</Badge>
                        <span>{p.title}</span>
                      </div>
                      <div className="wiki-item-sub">{plain(p.summary)}</div>
                    </button>
                  ))}
                  {more ? (
                    <button className="wiki-more" disabled={loadingMore} onClick={() => void loadMore()}>
                      {loadingMore ? <Spinner size={12} /> : null}加载更多
                    </button>
                  ) : null}
                </>
              )}
            </div>
          </aside>
          <section className="wiki-main">
            {current ? (
              <PageView kbId={kb.id} slug={current} onOpen={setCurrent} onDoc={onOpenDoc ?? setDoc} onChanged={() => void load()} canEdit={canEdit} />
            ) : (
              <Empty icon={<BookOpen size={32} />} title={active ? 'Wiki 生成中' : '选择左侧的页面'} hint={active ? '文档摘要完成后会逐篇生成，几分钟后刷新看看。' : undefined} />
            )}
          </section>
        </div>
      )}
      {doc ? <DocDrawer docId={doc} features={kb.features} onClose={() => setDoc(null)} onChanged={() => undefined} /> : null}
      {showProgress && status ? (
        <Modal title="Wiki 生成进度" onClose={() => setShowProgress(false)}>
          <p>文档解析与 Wiki 生成分别执行。解析完成后，Wiki 仍可能在生成或等待重试。</p>
          <p>待完成任务：{status.pending_jobs}；生成中：{status.documents.processing ?? 0}；排队中：{status.documents.pending ?? 0}；失败：{failed}。</p>
          {(status.tasks ?? []).map((task) => (
            <div key={task.id} className="wiki-failed-item">
              <button className="link-btn" onClick={() => { setShowProgress(false); (onOpenDoc ?? setDoc)(task.id); }}>{task.title}</button>
              <div className="muted">{task.message}</div>
            </div>
          ))}
          {!(status.tasks?.length) ? <p className="muted">后端尚未提供逐项任务信息，进度会自动刷新。</p> : null}
        </Modal>
      ) : null}
    </div>
  );
}
