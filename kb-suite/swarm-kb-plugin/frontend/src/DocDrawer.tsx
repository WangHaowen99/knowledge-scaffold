import { ChevronRight, Crosshair, Download, FolderTree, MessageSquareText, Pencil, RotateCcw, Square, Trash2, X } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import FileView, { canPreview } from './FileView';
import type { ChunkBox } from './PdfView';
import Markdown from './Markdown';
import ActionButtons from './actions';
import { locate } from './evidence';
import { downloadOriginal, releaseFile } from './fileStore';
import { canDownload, canOpenOriginal } from './permissions';
import { canLocate, focusView, linesOf, matchesCitation, previewKind, textWindow, withoutInlineImages, type Focus } from './preview';
import { ENRICH_LABEL, enrichBusy, enrichItems, formatBytes, formatTime, locatorText, sourceLabel, statusOf, summaryBusy, typeTag } from './format';
import { declaredActions, declaredViews, has, offers, useKbScope } from './backend';
import { documentErrors } from './documentErrors';
import { docTabs, type DocView } from './docTabs';
import { accessDenied, rpc } from './rpc';
import { usePolling } from './usePolling';
import { errorText, useToast } from './toast';
import type { ChunkItem, DocumentItem } from './types';
import { Badge, Button, Empty, Menu, Spinner, Tabs, useConfirm } from './ui';
import { PlainText, SlotView, ViewPane, textOf, useViewContent } from './views';

type View = DocView;

const L1_PREVIEW_CHARS = 60000;
// chunks read for the boxes over a PDF original
const BOX_CHUNKS_MAX = 1000;

type FilePayload = { content_type: string; data: string; file_name?: string | null };

function save(file: FilePayload, name: string) {
  const bytes = Uint8Array.from(window.atob(file.data), (c) => c.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], { type: file.content_type }));
  const a = document.createElement('a');
  a.href = url;
  a.download = file.file_name || name;
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 10000);
}

const WIKI_TYPE_LABEL: Record<string, string> = { entity: '实体', concept: '概念', summary: '文档', index: '索引' };

/** A chunk's heading path ("第四章 失水与补水 > 4.2 失水量控制") as its parts. */
function headingParts(header: string): string[] {
  return header
    .split(/\s+>\s+/)
    .map((p) => p.trim())
    .filter(Boolean);
}

function ChunkCard({
  chunk,
  onSaved,
  editable,
  onLocate,
  onOpenWiki,
  expanded = false,
  onClose,
}: {
  chunk: ChunkItem;
  onSaved: (questions: string[]) => void;
  editable: boolean;
  onLocate?: () => void;
  onOpenWiki?: (slug: string) => void;
  /** the chunk on its own beside the original (all of it, questions as a list) instead of a card in the chunk list */
  expanded?: boolean;
  onClose?: () => void;
}) {
  const notify = useToast();
  const [open, setOpen] = useState(expanded);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const where = locatorText(chunk.source_locators);
  const body = withoutInlineImages(chunk.content);
  const place = where || (chunk.line_start != null ? `第 ${chunk.line_start} 行` : '');
  const heading = headingParts(chunk.context_header ?? '');
  const startEdit = () => {
    setDraft((chunk.questions ?? []).join('\n'));
    setEditing(true);
  };
  const save = async () => {
    setBusy(true);
    try {
      const questions = draft.split('\n').map((q) => q.trim()).filter(Boolean);
      const res = await rpc.call<{ questions: string[] }>('chunks.questions', { chunk_id: chunk.id, questions });
      onSaved(res.questions);
      setEditing(false);
      notify('问题已更新');
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      setBusy(false);
    }
  };
  const editor = (
    <div className="chunk-editor">
      <textarea className="textarea" style={{ minHeight: 80 }} value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="每行一个问题；清空保存即删除" />
      <div className="row-inline" style={{ marginTop: 6 }}>
        <Button size="sm" onClick={() => setEditing(false)}>
          取消
        </Button>
        <Button size="sm" variant="primary" disabled={busy} onClick={save}>
          {busy ? <Spinner /> : null}保存
        </Button>
      </div>
    </div>
  );
  const wikiChips = chunk.wiki_pages?.length
    ? chunk.wiki_pages.map((w) => (
        <button key={w.slug} className={`wiki-chip wiki-chip-${w.page_type}`} title={WIKI_TYPE_LABEL[w.page_type]} disabled={!onOpenWiki} onClick={() => onOpenWiki?.(w.slug)}>
          <i />
          {w.title}
        </button>
      ))
    : null;
  const questions = chunk.questions ?? [];

  if (expanded) {
    return (
      <div className="chunk-detail">
        <div className="chunk-detail-head">
          <span className="chunk-no chunk-no-strong">#{chunk.seq}</span>
          {place ? <span>{place}</span> : null}
          {chunk.chunk_type !== 'text' ? <Badge tone="info">{chunk.chunk_type}</Badge> : null}
          <span className="grow" />
          {onClose ? (
            <button className="icon-btn" title="关闭" onClick={onClose}>
              <X size={14} />
            </button>
          ) : null}
        </div>
        {heading.length ? (
          <div className="chunk-path">
            {heading.map((part, i) => (
              <span key={`${i}-${part}`}>
                {i ? <ChevronRight size={12} /> : null}
                {part}
              </span>
            ))}
          </div>
        ) : null}
        <div className="chunk-detail-content">{withoutInlineImages(chunk.content)}</div>
        {questions.length || editable ? (
          <section className="chunk-section">
            <div className="chunk-section-head">
              <span>生成的问题</span>
              {editable && !editing ? (
                <button className="link-btn" onClick={startEdit}>
                  <Pencil size={11} /> {questions.length ? '编辑问题' : '添加问题'}
                </button>
              ) : null}
            </div>
            {editing ? editor : null}
            {!editing && questions.length
              ? questions.map((q) => (
                  <div key={q} className="q-item">
                    <span className="q-mark">问</span>
                    {q}
                  </div>
                ))
              : null}
            {!editing && !questions.length ? <div className="muted q-empty">还没有生成问题</div> : null}
          </section>
        ) : null}
        {wikiChips ? (
          <section className="chunk-section">
            <div className="chunk-section-head">
              <span>Wiki</span>
            </div>
            <div className="chunk-wiki-chips">{wikiChips}</div>
          </section>
        ) : null}
      </div>
    );
  }

  return (
    <div className="chunk">
      <div className="chunk-head">
        <span className="chunk-no">#{chunk.seq}</span>
        {chunk.chunk_type !== 'text' ? <Badge tone="info">{chunk.chunk_type}</Badge> : null}
        {place ? <span>{place}</span> : null}
        {heading.length ? (
          <span className="chunk-header" title={heading.join(' › ')}>
            · {heading.join(' › ')}
          </span>
        ) : null}
        {onLocate ? (
          <button className="link-btn chunk-locate" onClick={onLocate}>
            <Crosshair size={11} /> 定位
          </button>
        ) : null}
      </div>
      <div className={`chunk-content ${open ? '' : 'clamp'}`}>{body}</div>
      {body.length > 240 ? (
        <button className="link-btn" onClick={() => setOpen(!open)}>
          {open ? '收起' : '展开'}
        </button>
      ) : null}
      {editing ? (
        editor
      ) : questions.length ? (
        <div className="q-chips">
          {questions.map((q) => (
            <span key={q} className="q-chip" title={q}>
              {q}
            </span>
          ))}
          {editable ? (
            <button className="link-btn" onClick={startEdit}>
              <Pencil size={11} /> 编辑问题
            </button>
          ) : null}
        </div>
      ) : null}
      {wikiChips ? (
        <div className="chunk-wiki">
          <span className="chunk-wiki-label">Wiki</span>
          {wikiChips}
        </div>
      ) : null}
    </div>
  );
}

export default function DocDrawer({
  docId,
  onClose,
  onChanged,
  onDeleted,
  onUnavailable,
  listedDoc,
  features,
  focus: initialFocus,
  mode = 'drawer',
  onOpenInTree,
  onOpenWiki,
  pickChunk,
}: {
  docId: string;
  onClose: () => void;
  onChanged: () => void;
  onDeleted?: (id: string) => void;
  onUnavailable?: () => void;
  listedDoc?: DocumentItem;
  features?: string[];
  /** open at this place (evidence of a search hit): the original file where it can show it, else the text */
  focus?: Focus;
  /** ``card`` sits in the page next to a list instead of sliding over it */
  mode?: 'drawer' | 'card';
  /** shows 在目录中打开 (from search results) */
  onOpenInTree?: (doc: DocumentItem) => void;
  /** a Wiki page cited by a chunk */
  onOpenWiki?: (slug: string) => void;
  /** a card: the chunk to select on the original once its boxes are drawn */
  pickChunk?: string;
}) {
  const card = mode === 'card';
  const confirm = useConfirm();
  const can = (feature: string) => has({ features }, feature);
  const notify = useToast();
  // what the knowledge base's backend declares (contract section 9); nothing outside a knowledge base page
  const scope = useKbScope();
  const docActions = declaredActions(scope?.backend, scope?.kb, 'document');
  const docViews = declaredViews(scope?.backend, scope?.kb, 'document');
  const [doc, setDoc] = useState<DocumentItem | null>(null);
  const listedDownload = listedDoc?.can_download;
  const allowUpdate = can('documents.reprocess') && listedDoc?.can_update !== false && doc?.can_update !== false;
  const allowDelete = can('documents.delete') && listedDoc?.can_delete !== false && doc?.can_delete !== false;
  const exportGrant = scope?.kb.access?.actions?.includes('download') ?? true;
  const exportFormats = doc && listedDownload !== false && canDownload(doc, exportGrant) && offers(scope?.kb, 'documents.export')
    ? scope?.backend?.export_formats ?? [] : [];
  const allowFile = doc?.source_type === 'file' && listedDownload !== false &&
    canOpenOriginal(scope?.kb, doc, can('documents.file'), rpc.enterprise);
  const [view, setView] = useState<View>(initialFocus ? 'content' : 'summary');
  // views shown inside another tab (contract 9.3 slot): another format of the text, more about the original
  const contentVariant = docViews.find((v) => v.slot === 'content');
  const fileSlots = docViews.filter((v) => v.slot === 'file');
  const [contentFormat, setContentFormat] = useState<'base' | 'variant'>('base');
  // names the views gave themselves for this document (DA's 原始 L2 that fell back to the full text)
  const [viewLabels, setViewLabels] = useState<Record<string, string | null>>({});
  const [focus, setFocus] = useState<Focus | undefined>(initialFocus);
  const ranged = offers(scope?.kb, 'documents.file.range');
  const [content, setContent] = useState<string | null>(null);
  const [chunks, setChunks] = useState<ChunkItem[]>([]);
  const [chunkTotal, setChunkTotal] = useState(0);
  const [loadingChunks, setLoadingChunks] = useState(false);
  const [acting, setActing] = useState(false);
  const operation = useRef(false);
  const currentDoc = useRef(docId);
  const unavailable = useRef(onUnavailable ?? onClose);
  unavailable.current = onUnavailable ?? onClose;
  const revision = useRef(0);
  const permission = useRef({ allowFile, exportFormats });
  permission.current = { allowFile, exportFormats };
  const refuseRead = useCallback((err: unknown) => {
    if (!accessDenied(err) || currentDoc.current !== docId || operation.current) return;
    revision.current++;
    releaseFile(docId);
    setDoc(null);
    unavailable.current();
  }, [docId]);

  const close = useRef(onClose);
  close.current = onClose;
  const citation = initialFocus?.citation;
  const checkBuild = useCallback((fresh: DocumentItem) => {
    if (!citation || matchesCitation(fresh, citation)) return true;
    releaseFile(docId);
    setDoc(null);
    setContent(null);
    close.current();
    notify('出处版本已变化，请重新检索', true);
    return false;
  }, [citation, docId, notify]);

  const loadDoc = useCallback(async () => {
    const request = ++revision.current;
    try {
      const fresh = await rpc.call<DocumentItem>('docs.get', { doc_id: docId });
      if (request === revision.current && currentDoc.current === docId && !operation.current && checkBuild(fresh)) setDoc(fresh);
    } catch (err) {
      if (request !== revision.current || currentDoc.current !== docId || operation.current) return;
      refuseRead(err);
      notify(errorText(err), true);
    }
  }, [docId, notify, refuseRead, checkBuild]);


  // another document opened in the same drawer: drop what was loaded for the previous one
  useEffect(() => {
    currentDoc.current = docId;
    setDoc(null);
    setContent(null);
    setChunks([]);
    setChunkTotal(0);
    setContentFormat('base');
    setViewLabels({});
    return () => {
      currentDoc.current = '';
      revision.current++;
      releaseFile(docId);
    };
  }, [docId]);

  // a new place to show (from the caller, or a chunk's 定位)
  useEffect(() => {
    setFocus(initialFocus);
    if (initialFocus) {
      setView('content');
      // a place to show is marked in the Markdown text, not in another format of it
      setContentFormat('base');
    }
  }, [initialFocus]);

  const showsFile = Boolean(doc && allowFile && canPreview(doc));
  useEffect(() => {
    if (showsFile) return;
    releaseFile(docId);
    if (view === 'file') setView('content');
  }, [showsFile, docId, view]);
  // a backend that shows no chunks (DA): no chunk tab, no chunk boxes over the original
  const hiddenTabs = scope?.backend?.hide_tabs ?? [];
  const showsChunks = !hiddenTabs.includes('chunks');
  // a card opens on the original file when it can show it, else on the chunks of a parsed document
  const opened = useRef<string | null>(null);
  useEffect(() => {
    if (!card || !doc || opened.current === doc.id) return;
    opened.current = doc.id;
    if (!focus) setView(showsFile ? 'file' : doc.parse_status === 'completed' && showsChunks ? 'chunks' : 'summary');
  }, [card, doc, focus, showsFile, showsChunks]);
  // once the document is known, the place goes to the original file when it can show it there
  useEffect(() => {
    if (!doc || !focus) return;
    setView(focusView(focus, previewKind(doc.file_type), showsFile));
    setContentFormat('base');
  }, [doc?.id, focus, showsFile]);

  const busy = doc ? statusOf(doc).busy || enrichBusy(doc) : false;
  usePolling(loadDoc, busy ? 3000 : 15000);

  const completed = doc?.parse_status === 'completed';
  const variantText = textOf(useViewContent(contentVariant, docId, view === 'content' && completed))?.text ?? null;

  useEffect(() => {
    if (view !== 'content' || !completed || content !== null) return;
    let active = true;
    rpc
      .call<string>('docs.content', { doc_id: docId, level: 'L1' })
      .then(async (text) => {
        // docs.content reads the active build. It may have changed while the request was in flight.
        if (active && citation) {
          const fresh = await rpc.call<DocumentItem>('docs.get', { doc_id: docId });
          if (!active || !checkBuild(fresh)) return;
        }
        if (active) setContent(text);
      })
      .catch((err) => {
        if (!active) return;
        if (rpc.enterprise) refuseRead(err);
        notify(errorText(err), true);
      });
    return () => { active = false; };
  }, [view, completed, content, docId, notify, refuseRead, citation, checkBuild]);

  // a card shows every chunk with a place on a PDF page as a box over the original
  const [boxChunks, setBoxChunks] = useState<ChunkItem[] | null>(null);
  const [picked, setPicked] = useState<string | null>(pickChunk ?? null);
  useEffect(() => setPicked(pickChunk ?? null), [pickChunk]);
  const wantBoxes = card && showsFile && showsChunks && view === 'file' && completed && previewKind(doc?.file_type) === 'pdf';
  useEffect(() => {
    if (!wantBoxes || boxChunks !== null) return undefined;
    let live = true;
    (async () => {
      const all: ChunkItem[] = [];
      for (let offset = 0; offset < BOX_CHUNKS_MAX; offset += 200) {
        const res = await rpc.call<{ items: ChunkItem[]; total: number }>('docs.chunks', { doc_id: docId, offset, limit: 200 });
        all.push(...res.items);
        if (all.length >= res.total || !res.items.length) break;
      }
      if (live) setBoxChunks(all);
    })().catch(() => live && setBoxChunks([]));
    return () => {
      live = false;
    };
  }, [wantBoxes, boxChunks, docId]);
  const boxes = useMemo<ChunkBox[]>(
    () =>
      (boxChunks ?? []).flatMap((c) =>
        c.source_locators
          .filter((l) => l.page && Array.isArray(l.bbox) && l.bbox.length === 4)
          .map((l) => ({ id: c.id, label: String(c.seq), page: l.page as number, bbox: l.bbox as number[] })),
      ),
    [boxChunks],
  );
  const pickedChunk = boxChunks?.find((c) => c.id === picked) ?? null;

  const loadChunks = useCallback(
    async (offset: number) => {
      setLoadingChunks(true);
      try {
        const res = await rpc.call<{ items: ChunkItem[]; total: number }>('docs.chunks', { doc_id: docId, offset, limit: 30 });
        setChunks((cur) => (offset === 0 ? res.items : [...cur, ...res.items]));
        setChunkTotal(res.total);
      } catch (err) {
        if (rpc.enterprise) refuseRead(err);
        if (currentDoc.current === docId && !operation.current) notify(errorText(err), true);
      } finally {
        setLoadingChunks(false);
      }
    },
    [docId, notify, refuseRead],
  );

  useEffect(() => {
    if (view === 'chunks' && completed && chunks.length === 0) void loadChunks(0);
  }, [view, completed, chunks.length, loadChunks]);

  const act = async (method: string, done: string, close = false) => {
    if (operation.current) return;
    operation.current = true;
    setActing(true);
    try {
      await rpc.call(method, { doc_id: docId });
      if (method === 'docs.delete') onDeleted?.(docId);
      notify(done);
      onChanged();
      if (close) onClose();
      else {
        setContent(null);
        setChunks([]);
        setBoxChunks(null);
        operation.current = false;
        void loadDoc();
      }
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      operation.current = false;
      setActing(false);
    }
  };

  const download = async () => {
    if (!doc || !allowFile) return;
    try {
      const backend = scope?.kb.backend;
      const ojw = backend ? backend.type === 'ojw-knora' || backend.id === 'ojw' : doc.kb_id.startsWith('ojw_');
      if (ojw && doc.file_size && doc.file_size > 20 * 1024 ** 2) {
        await downloadOriginal(docId, doc.file_name ?? 'file', doc.file_size,
          () => currentDoc.current === docId && permission.current.allowFile);
      } else {
        const file = await rpc.call<FilePayload>('docs.file', { doc_id: docId }, 300000);
        if (currentDoc.current === docId && permission.current.allowFile) save(file, doc.file_name ?? 'file');
      }
    } catch (err) {
      if (currentDoc.current !== docId) return;
      if (accessDenied(err)) void loadDoc();
      notify(errorText(err), true);
    }
  };

  const exportAs = async (format: string) => {
    if (!doc || !exportFormats.includes(format)) return;
    try {
      const file = await rpc.call<FilePayload>('docs.export', { doc_id: docId, format }, 300000);
      if (currentDoc.current === docId && permission.current.exportFormats.includes(format)) save(file, `${doc.title}.${format}`);
    } catch (err) {
      if (currentDoc.current !== docId) return;
      if (accessDenied(err)) void loadDoc();
      notify(errorText(err), true);
    }
  };

  const actionDone = () => {
    onChanged();
    setContent(null);
    setChunks([]);
    void loadDoc();
  };

  // the text around the place to show (its lines, or the evidence passage found in it) is what gets rendered
  const shown = useMemo(() => {
    if (content === null) return { text: '', firstLine: 1, truncated: false, highlight: null };
    const text = withoutInlineImages(content);
    const range =
      focus?.lineStart !== undefined
        ? { from: focus.lineStart, to: focus.lineEnd ?? focus.lineStart }
        : focus?.text
          ? linesOf(text, focus.text)
          : null;
    const part = textWindow(text, L1_PREVIEW_CHARS, range?.from);
    const shift = part.firstLine - 1;
    return { ...part, highlight: range ? { from: range.from - shift, to: range.to - shift } : null };
  }, [content, focus]);

  const locateChunk = async (chunk: ChunkItem) => {
    const place = await locate(chunk.anchor_id, { locators: chunk.source_locators, line_start: chunk.line_start }, offers(scope?.kb, 'evidence'));
    if (Object.keys(place).length) setFocus(place);
    else notify('无法定位', true);
  };

  const st = doc ? statusOf(doc) : null;

  const tabItems = docTabs({
    card,
    showsFile,
    chunkCount: doc?.chunk_count,
    labels: scope?.backend?.tab_labels,
    views: docViews,
    viewLabels,
    hidden: hiddenTabs,
  });
  const exportMenu =
    exportFormats.length === 1 ? (
      <Button size="sm" icon={<Download size={13} />} onClick={() => void exportAs(exportFormats[0])}>
        导出 {exportFormats[0].toUpperCase()}
      </Button>
    ) : exportFormats.length > 1 ? (
      <Menu label="导出" icon={<Download size={13} />} items={exportFormats.map((f) => ({ key: f, label: f.toUpperCase(), onSelect: () => void exportAs(f) }))} />
    ) : null;
  const confirmDelete = async () => {
    if (doc && (await confirm({ title: '删除文件', message: `删除「${doc.title}」？删除后不可恢复。` }))) void act('docs.delete', '已删除', true);
  };

  const messages = doc && documentErrors(doc, 'detail');
  const errors = doc && messages && (
    <>
      {messages.parse ? (
        <div className="error-box doc-upstream-error">
          {doc.error_code ? `[${doc.error_code}] ` : ''}
          {messages.parse}
        </div>
      ) : null}
      {messages.summary ? <div className="error-box doc-upstream-error">{messages.summary}</div> : null}
    </>
  );

  const head = !doc ? null : card ? (
    <div className="doc-card-head">
      <div className="doc-card-title-row">
        <span className={`type-tile type-${typeTag(doc).toLowerCase()}`}>{typeTag(doc).slice(0, 4)}</span>
        <div className="doc-card-title" title={doc.title}>
          {doc.title}
        </div>
        <div className="doc-card-tools">
          {onOpenInTree ? (
            <Button size="sm" icon={<FolderTree size={13} />} onClick={() => onOpenInTree(doc)}>
              在目录中打开
            </Button>
          ) : null}
          {allowUpdate ? (
            <button className="icon-btn" title="重新解析" onClick={() => void act('docs.reprocess', '已重新排队')}>
              <RotateCcw size={15} />
            </button>
          ) : null}
          {completed && can('questions') ? (
            <button
              className="icon-btn"
              title="重新生成问题"
              onClick={() => void act('docs.questions_regenerate', '已排队生成问题')}
            >
              <MessageSquareText size={15} />
            </button>
          ) : null}
          {st?.busy && doc.parse_status !== 'deleting' && can('documents.cancel') ? (
            <button className="icon-btn" title="取消处理" onClick={() => void act('docs.cancel', '已取消')}>
              <Square size={15} />
            </button>
          ) : null}
          {allowFile ? (
            <button className="icon-btn" title="下载原文件" onClick={download}>
              <Download size={15} />
            </button>
          ) : null}
          {allowDelete ? (
            <button className="icon-btn icon-btn-danger" title="删除" disabled={acting} onClick={confirmDelete}>
              {acting ? <Spinner size={15} /> : <Trash2 size={15} />}
            </button>
          ) : null}
          <button className="icon-btn" title="关闭" aria-label="关闭" onClick={onClose}>
            <X size={16} />
          </button>
        </div>
      </div>
      <div className="drawer-meta doc-card-meta">
        {st ? (
          <Badge tone={st.tone}>
            {st.busy ? <Spinner size={10} /> : null}
            {st.label}
          </Badge>
        ) : null}
        <span>
          {[
            typeTag(doc),
            doc.file_size ? formatBytes(doc.file_size) : '',
            doc.chunk_count ? `${doc.chunk_count.toLocaleString()} 个分块` : '',
            `更新于 ${formatTime(doc.processed_at ?? doc.created_at)}`,
          ]
            .filter(Boolean)
            .join(' · ')}
        </span>
        {enrichItems(doc).map((e) => (
          <span key={e.key} className={`enrich-flag enrich-${e.tone}`} title={`${e.label}${ENRICH_LABEL[e.status] ?? e.status}`}>
            {e.status === 'completed' ? <span>✓</span> : e.tone === 'info' ? <Spinner size={10} /> : null}
            <span>{e.label}</span>
            {e.status === 'failed' || e.status === 'partial' ? ` ${ENRICH_LABEL[e.status]}` : ''}
          </span>
        ))}
      </div>
      {errors}
      {exportMenu || docActions.length ? (
        <div className="drawer-actions">
          {exportMenu}
          <ActionButtons actions={docActions} target={{ doc_id: docId }} onDone={actionDone} />
        </div>
      ) : null}
      <Tabs<View> value={view} onChange={setView} items={tabItems} variant="pill" />
    </div>
  ) : (
    <div className="drawer-head">
      <div className="drawer-title-row">
        <div className="drawer-title">{doc.title}</div>
        <button className="icon-btn" onClick={onClose} aria-label="关闭">
          <X size={16} />
        </button>
      </div>
      <div className="drawer-meta">
        {st ? (
          <Badge tone={st.tone}>
            {st.busy ? <Spinner size={10} /> : null}
            {st.label}
          </Badge>
        ) : null}
        <span>{sourceLabel(doc)}</span>
        {doc.file_size ? <span>{formatBytes(doc.file_size)}</span> : null}
        {doc.chunk_count ? <span>{doc.chunk_count} 个分块</span> : null}
        <span>更新于 {formatTime(doc.processed_at ?? doc.created_at)}</span>
        {enrichItems(doc).map((e) => (
          <Badge key={e.key} tone={e.tone}>
            {e.label} {ENRICH_LABEL[e.status] ?? e.status}
          </Badge>
        ))}
      </div>
      {errors}
      <div className="drawer-actions">
        {allowFile ? (
          <Button size="sm" icon={<Download size={13} />} onClick={download}>
            下载原文件
          </Button>
        ) : null}
        {exportMenu}
        {allowUpdate ? (
          <Button size="sm" icon={<RotateCcw size={13} />} onClick={() => void act('docs.reprocess', '已重新排队')}>
            重新解析
          </Button>
        ) : null}
        {completed && can('questions') ? (
          <Button
            size="sm"
            icon={<MessageSquareText size={13} />}
            onClick={() => void act('docs.questions_regenerate', '已排队生成问题')}
          >
            重新生成问题
          </Button>
        ) : null}
        {st?.busy && doc.parse_status !== 'deleting' && can('documents.cancel') ? (
          <Button size="sm" icon={<Square size={13} />} onClick={() => void act('docs.cancel', '已取消')}>
            取消处理
          </Button>
        ) : null}
        <ActionButtons actions={docActions} target={{ doc_id: docId }} onDone={actionDone} />
        {allowDelete ? (
          <Button size="sm" variant="danger" disabled={acting} icon={acting ? <Spinner size={13} /> : <Trash2 size={13} />} onClick={confirmDelete}>
            删除
          </Button>
        ) : null}
      </div>
      <Tabs<View> value={view} onChange={setView} items={tabItems} />
    </div>
  );

  const inner = !doc ? (
    <div className="empty">
      <Spinner size={18} />
    </div>
  ) : (
    <>
      {head}
      <div className="drawer-body">
        {view === 'summary' ? (
          doc.summary ? (
            <>
              {card ? <h3 className="doc-section-title">摘要</h3> : null}
              {doc.summary_status === 'failed' ? (
                <div className="error-box summary-fallback-notice" role="alert">
                  <div>摘要生成失败，下方显示的是后端回退内容（非正式摘要）。</div>
                  {doc.summary_error ? <div>{doc.summary_error}</div> : null}
                </div>
              ) : null}
              <Markdown text={doc.summary} />
            </>
          ) : doc.summary_status === 'failed' ? (
            <div className="doc-upstream-error">
              <Empty title="暂无摘要" hint={messages?.summary ?? undefined} />
            </div>
          ) : summaryBusy(doc) || st?.busy ? (
            <Empty icon={<Spinner size={18} />} title="摘要生成中" hint="文档处理完成后会自动生成摘要。" />
          ) : (
            <Empty title="暂无摘要" />
          )
        ) : null}
        {view === 'content' ? (
          !completed ? (
            <Empty title="文档还没有处理完成" />
          ) : content === null ? (
            <div className="empty">
              <Spinner size={18} />
            </div>
          ) : (
            <>
              {contentVariant && variantText ? (
                <div className="format-switch">
                  <Tabs<'base' | 'variant'>
                    variant="pill"
                    value={contentFormat}
                    onChange={setContentFormat}
                    items={[
                      { key: 'base', label: contentVariant.base_label || '正文' },
                      { key: 'variant', label: contentVariant.label },
                    ]}
                  />
                </div>
              ) : null}
              {contentFormat === 'variant' && variantText ? <PlainText text={variantText} /> : null}
              {contentFormat === 'variant' && variantText ? null : <Markdown text={shown.text} highlight={shown.highlight} />}
              {shown.truncated && !(contentFormat === 'variant' && variantText) ? (
                <div className="muted" style={{ marginTop: 12 }}>
                  {shown.firstLine > 1
                    ? `正文共 ${content.length.toLocaleString()} 字，这里显示定位处附近。`
                    : `正文共 ${content.length.toLocaleString()} 字，这里只预览前 ${L1_PREVIEW_CHARS.toLocaleString()} 字。`}
                </div>
              ) : null}
            </>
          )
        ) : null}
        {view === 'file' && showsFile ? (
          boxes.length ? (
            <div className={`file-split ${pickedChunk ? 'file-split-open' : ''}`}>
              <div className="file-split-main">
                <FileView doc={doc} ranged={ranged} focus={focus} layer={{ boxes, active: picked, onPick: setPicked }} />
              </div>
              {pickedChunk ? (
                <aside className="chunk-side" aria-label="分块">
                  <ChunkCard
                    key={pickedChunk.id}
                    chunk={pickedChunk}
                    expanded
                    onClose={() => setPicked(null)}
                    editable={can('questions')}
                    onOpenWiki={onOpenWiki}
                    onSaved={(questions) => setBoxChunks((cur) => (cur ?? []).map((x) => (x.id === pickedChunk.id ? { ...x, questions } : x)))}
                  />
                </aside>
              ) : null}
            </div>
          ) : (
            <FileView doc={doc} ranged={ranged} focus={focus} />
          )
        ) : null}
        {view === 'file' && showsFile ? fileSlots.map((v) => <SlotView key={v.id} view={v} docId={docId} />) : null}
        {view === 'chunks' ? (
          !completed ? (
            <Empty title="文档还没有处理完成" />
          ) : (
            <>
              {chunks.map((c) => (
                <ChunkCard
                  key={c.id}
                  chunk={c}
                  editable={can('questions')}
                  onLocate={
                    canLocate(c.anchor_id, { locators: c.source_locators, line_start: c.line_start }) ? () => void locateChunk(c) : undefined
                  }
                  onOpenWiki={onOpenWiki}
                  onSaved={(questions) => setChunks((cur) => cur.map((x) => (x.id === c.id ? { ...x, questions } : x)))}
                />
              ))}
              {loadingChunks ? <Spinner /> : null}
              {!loadingChunks && chunks.length < chunkTotal ? (
                <Button size="sm" onClick={() => void loadChunks(chunks.length)}>
                  加载更多（{chunks.length}/{chunkTotal}）
                </Button>
              ) : null}
            </>
          )
        ) : null}
        {docViews
          .filter((v) => view === `view:${v.id}`)
          .map((v) => (
            <ViewPane
              key={v.id}
              view={v}
              target={{ doc_id: docId }}
              onLabel={(label) => setViewLabels((cur) => (cur[v.id] === label ? cur : { ...cur, [v.id]: label }))}
            />
          ))}
        {view === 'info' ? (
          <dl className="info-grid">
            <dt>文档 ID</dt>
            <dd>
              <code className="id-chip">{doc.id}</code>
            </dd>
            <dt>来源</dt>
            <dd>{doc.source_type === 'url' ? doc.source_url : doc.file_name ?? '粘贴文本'}</dd>
            <dt>位置</dt>
            <dd>{doc.folder_path ? doc.folder_path : '根目录'}</dd>
            <dt>解析引擎</dt>
            <dd>{doc.engine ?? '—'}</dd>
            <dt>正文字数</dt>
            <dd>{doc.l1_chars != null ? doc.l1_chars.toLocaleString() : '—'}</dd>
            <dt>分块数</dt>
            <dd>{doc.chunk_count?.toLocaleString() ?? '—'}</dd>
            <dt>摘要</dt>
            <dd>{ENRICH_LABEL[doc.summary_status] ?? doc.summary_status}</dd>
            <dt>生成问题</dt>
            <dd>
              {ENRICH_LABEL[doc.question_status] ?? doc.question_status}
              {doc.question_count ? `，共 ${doc.question_count} 个` : ''}
            </dd>
            <dt>Wiki</dt>
            <dd>
              {ENRICH_LABEL[doc.wiki_status] ?? doc.wiki_status}
              {doc.wiki_error ? `：${doc.wiki_error}` : ''}
            </dd>
            <dt>上传时自定义</dt>
            <dd>{Object.keys(doc.process_overrides ?? {}).length ? <code>{JSON.stringify(doc.process_overrides)}</code> : '无'}</dd>
            <dt>创建时间</dt>
            <dd>{formatTime(doc.created_at)}</dd>
            <dt>完成时间</dt>
            <dd>{formatTime(doc.processed_at)}</dd>
          </dl>
        ) : null}
      </div>
    </>
  );

  if (card) return <section className="doc-card" aria-label="文档详情">{inner}</section>;
  return (
    <>
      <div className="drawer-mask" onClick={onClose} />
      <aside className={`drawer ${view === 'file' ? 'drawer-wide' : ''}`} aria-label="文档详情">
        {inner}
      </aside>
    </>
  );
}
