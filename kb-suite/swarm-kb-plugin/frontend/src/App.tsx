import { Check, Database, MoreHorizontal, Plus, Search, Upload, X } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import FilesTab from './FilesTab';
import { DocumentListCache } from './documentListCache';
import KbTree from './KbTree';
import { useKbSnapshot } from './useKbSnapshot';
import { parseKbRoute, resolveKbRoute, type KbRoute } from './route';
import ActionButtons from './actions';
import GenericSettings from './GenericSettings';
import { EnrichSection, ParsingSection, WikiSection } from './KbConfigForm';
import SchemaForm, { schemaDefaults, schemaProblems } from './SchemaForm';
import SearchTab from './SearchTab';
import ParserSettings from './ParserSettings';
import SettingsTab, { useConfigDraft } from './SettingsTab';
import WikiTab, { forgetWiki } from './WikiTab';
import { JobsTab, useJobs } from './jobs';
import { ancestors, buildTree, findFolder, hitFolders, normFolder, type FolderNode } from './folders';
import { UploadMenu, UploadTray, useUploader } from './uploader';
import { KbScopeContext, declaredActions, declaredViews, has, nativeConfig, offers, useBackends, type ActionDecl, type BackendInfo } from './backend';
import { useConfigMeta } from './meta';
import type { Focus } from './preview';
import { rpc } from './rpc';
import { usePolling } from './usePolling';
import { ToastProvider, errorText, useToast } from './toast';
import type { ConfigMeta, DocumentItem, KnowledgeBase, SearchHit } from './types';
import { Badge, Button, ConfirmProvider, Empty, Field, Modal, Spinner, Switch, Tabs, useConfirm } from './ui';
import { ViewPane } from './views';

type Tab = 'files' | 'wiki' | 'jobs' | 'settings' | `view:${string}`;
type CreateSection = 'parsing' | 'enrich' | 'wiki';

// what each kind of knowledge backend is good at, in a few words for the new knowledge base dialog
const BACKEND_NOTES: Record<string, string> = {
  'kb-service': '解析、问题生成、Wiki',
  weknora: '解析、混合检索、Wiki',
  deepanalyze: '深度预处理、质量审计',
  'ojw-knora': '混合检索、版本引用、原页定位',
};
const backendNote = (b: BackendInfo) => (!b.healthy ? '暂时连不上' : BACKEND_NOTES[b.type] ?? '');

function BackendPicker({ backends, value, onChange }: { backends: BackendInfo[]; value: string; onChange: (id: string) => void }) {
  if (backends.length < 2) return null;
  return (
    <div className="backend-cards" role="radiogroup" aria-label="知识后端">
      {backends.map((b) => (
        <button
          key={b.id}
          type="button"
          role="radio"
          aria-checked={b.id === value}
          disabled={!b.healthy}
          className={`backend-card ${b.id === value ? 'backend-card-on' : ''}`}
          title={b.label}
          onClick={() => onChange(b.id)}
        >
          <b>{b.label}</b>
          <span className="backend-card-note">{backendNote(b)}</span>
          {b.id === value ? (
            <span className="backend-card-check" aria-hidden>
              <Check size={11} strokeWidth={3} />
            </span>
          ) : null}
        </button>
      ))}
    </div>
  );
}

function CreateKbModal({ onClose, onCreated }: { onClose: () => void; onCreated: (kb: KnowledgeBase) => void }) {
  const all = useBackends();
  const backends = useMemo(() => (all ?? []).filter((b) => b.features.includes('kbs.write')), [all]);
  const [picked, setPicked] = useState('');
  const backend = backends.find((b) => b.id === picked) ?? backends.find((b) => b.default && b.healthy) ?? backends.find((b) => b.healthy);
  // talking to kb-service directly (no gateway) there is no backend list and kb-service's own form applies
  const native = all !== null && (all.length === 0 || backend?.features.includes('config.meta'));
  const meta = useConfigMeta(native ? backend?.id ?? '' : null);
  const picker = <BackendPicker backends={backends} value={backend?.id ?? ''} onChange={setPicked} />;
  if (all !== null && all.length > 0 && !backend) {
    return (
      <Modal title="新建知识库" onClose={onClose}>
        <div className="empty-hint">没有可以新建知识库的知识后端。</div>
      </Modal>
    );
  }
  if (all === null || (native && !meta)) {
    return (
      <Modal title="新建知识库" onClose={onClose}>
        <div className="empty">
          <Spinner size={18} />
        </div>
      </Modal>
    );
  }
  if (!native && backend) {
    return <CreateGenericForm key={backend.id} backend={backend} picker={picker} onClose={onClose} onCreated={onCreated} />;
  }
  return <CreateKbForm key={backend?.id ?? ''} meta={meta as ConfigMeta} backend={backend?.id} picker={picker} onClose={onClose} onCreated={onCreated} />;
}

function CreateGenericForm({
  backend,
  picker,
  onClose,
  onCreated,
}: {
  backend: BackendInfo;
  picker: ReactNode;
  onClose: () => void;
  onCreated: (kb: KnowledgeBase) => void;
}) {
  const notify = useToast();
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [config, setConfig] = useState<Record<string, unknown>>(() => schemaDefaults(backend.config_schema));
  const [busy, setBusy] = useState(false);
  const invalid = schemaProblems(backend.config_schema, config).length > 0;
  const submit = async () => {
    if (!name.trim() || invalid) return;
    setBusy(true);
    try {
      const kb = await rpc.call<KnowledgeBase>('kbs.create', {
        name: name.trim(),
        description,
        backend: backend.id,
        ...(backend.config_schema ? { config } : {}),
      });
      notify('知识库已创建');
      onCreated(kb);
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal
      title="新建知识库"
      width={680}
      className="create-modal"
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>取消</Button>
          <Button variant="primary" disabled={!name.trim() || invalid || busy} onClick={submit}>
            {busy ? <Spinner /> : null}创建
          </Button>
        </>
      }
    >
      {picker}
      <Field label="名称">
        <input className="input" autoFocus value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />
      </Field>
      <Field label="说明" hint="写清楚这个知识库装了什么，agent 会据此判断要不要检索它。">
        <textarea className="textarea" style={{ minHeight: 90 }} value={description} onChange={(e) => setDescription(e.target.value)} />
      </Field>
      {backend.config_schema ? <SchemaForm schema={backend.config_schema} value={config} onChange={setConfig} /> : null}
    </Modal>
  );
}

function CreateKbForm({
  meta,
  backend,
  picker,
  onClose,
  onCreated,
}: {
  meta: ConfigMeta;
  backend?: string;
  picker: ReactNode;
  onClose: () => void;
  onCreated: (kb: KnowledgeBase) => void;
}) {
  const notify = useToast();
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [busy, setBusy] = useState(false);
  const [more, setMore] = useState<CreateSection | null>(null);
  const { config, patch, setLanguage } = useConfigDraft(meta.defaults);
  const submit = async () => {
    if (!name.trim()) return;
    setBusy(true);
    try {
      const kb = await rpc.call<KnowledgeBase>('kbs.create', { name: name.trim(), description, config, backend });
      notify('知识库已创建');
      onCreated(kb);
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal
      title="新建知识库"
      width={more ? 760 : 680}
      className="create-modal"
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>取消</Button>
          <Button variant="primary" disabled={!name.trim() || busy} onClick={submit}>
            {busy ? <Spinner /> : null}创建
          </Button>
        </>
      }
    >
      {picker}
      <Field label="名称">
        <input className="input" autoFocus value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />
      </Field>
      <Field label="说明" hint="写清楚这个知识库装了什么，agent 会据此判断要不要检索它。">
        <textarea className="textarea" style={{ minHeight: 90 }} value={description} onChange={(e) => setDescription(e.target.value)} />
      </Field>
      <div className="create-switches">
        <Switch checked={config.indexing.rag_enabled} onChange={(v) => patch('indexing', { rag_enabled: v })} label="RAG 检索" hint="切分、向量化、建关键词索引" />
        <Switch checked={config.questions.enabled} disabled={!config.indexing.rag_enabled} onChange={(v) => patch('questions', { enabled: v })} label="AI 问题生成" hint="为分块生成问题，提高召回" />
        <Switch checked={config.wiki.enabled} onChange={(v) => patch('wiki', { enabled: v })} label="Wiki 知识库" hint="把文档整理成相互链接的页面" />
      </div>
      <div className="create-sections">
        <Tabs<CreateSection | 'none'>
          variant="pill"
          value={more ?? 'none'}
          onChange={(k) => setMore(k === 'none' || k === more ? null : k)}
          items={[
            { key: 'parsing', label: '解析与分块' },
            { key: 'enrich', label: '文档增强' },
            { key: 'wiki', label: 'Wiki' },
          ]}
        />
      </div>
      {more ? (
        <div className="create-more">
          {more === 'parsing' ? <ParsingSection config={config} meta={meta} patch={patch} setLanguage={setLanguage} /> : null}
          {more === 'enrich' ? <EnrichSection config={config} meta={meta} patch={patch} /> : null}
          {more === 'wiki' ? <WikiSection config={config} meta={meta} patch={patch} /> : null}
        </div>
      ) : null}
    </Modal>
  );
}

/**
 * The knowledge base's declared actions behind a 「⋯」 button. The action buttons stay mounted while the list
 * is closed, because the confirmation, parameter and result dialogs they open live inside them.
 */
function KbMoreMenu({ actions, kbId, onDone }: { actions: ActionDecl[]; kbId: string; onDone: () => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return undefined;
    const close = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && setOpen(false);
    const esc = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false);
    document.addEventListener('mousedown', close);
    document.addEventListener('keydown', esc);
    return () => {
      document.removeEventListener('mousedown', close);
      document.removeEventListener('keydown', esc);
    };
  }, [open]);
  return (
    <div className="kb-more" ref={ref}>
      <button
        type="button"
        className="kb-more-btn"
        aria-label="更多操作"
        title="更多操作"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <MoreHorizontal size={16} />
      </button>
      <div
        className={`kb-more-list ${open ? 'kb-more-list-open' : ''}`}
        role={open ? 'menu' : undefined}
        onClick={(e) => {
          if (open && (e.target as HTMLElement).closest('.btn')) setOpen(false);
        }}
      >
        <ActionButtons actions={actions} target={{ kb_id: kbId }} onDone={onDone} />
      </div>
    </div>
  );
}

function Shell() {
  const [documentPages] = useState(() => new DocumentListCache());
  const notify = useToast();
  const confirm = useConfirm();
  const [kbs, setKbs] = useState<KnowledgeBase[] | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [folder, setFolder] = useState('');
  const [tab, setTab] = useState<Tab>('files');
  const [openDoc, setOpenDoc] = useState<string | null>(null);
  // a Wiki page to open in the Wiki tab (from a search hit)
  const [wikiPage, setWikiPage] = useState<{ kbId: string; slug: string } | null>(null);
  // a search hit opened in the tree: where on the file and which chunk
  const [openPlace, setOpenPlace] = useState<{ docId: string; focus?: Focus; chunkId?: string } | null>(null);
  const [searchText, setSearchText] = useState('');
  const [searchQuery, setSearchQuery] = useState('');
  const [searchHits, setSearchHits] = useState<SearchHit[] | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [dragging, setDragging] = useState(false);
  const [creating, setCreating] = useState(false);
  const [parsersOpen, setParsersOpen] = useState(false);
  const [connected, setConnected] = useState(rpc.connected);
  const [unavailable, setUnavailable] = useState<{ id: string; label: string; error: string | null }[]>([]);
  const [treeUpload, setTreeUpload] = useState<string | null>(null);
  const [deletingFolder, setDeletingFolder] = useState<string | null>(null);
  const listLoading = useRef(false);
  const treeInput = useRef<HTMLInputElement>(null);
  const backends = useBackends();
  // `#/kbs/…` from another plugin's page (route.ts); cleared once followed so the same link works again
  const [route, setRoute] = useState<KbRoute | null>(() => parseKbRoute(window.location.hash));
  const followed = useCallback(() => {
    window.history.replaceState(null, '', window.location.pathname + window.location.search);
    setRoute(null);
  }, []);

  useEffect(() => {
    const onHash = () => setRoute(parseKbRoute(window.location.hash));
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  useEffect(() => {
    const off = rpc.onStatus(setConnected);
    // the socket opens on module load and may have connected before this effect ran
    setConnected(rpc.connected);
    return off;
  }, []);

  const loadKbs = useCallback(async () => {
    if (listLoading.current) return;
    listLoading.current = true;
    try {
      const res = await rpc.call<{ items: KnowledgeBase[]; unavailable_backends?: { id: string; label: string; error: string | null }[] }>(
        'kbs.list',
      );
      setKbs(res.items);
      setUnavailable(res.unavailable_backends ?? []);
      setSelected((cur) => (cur && res.items.some((k) => k.id === cur) ? cur : res.items[0]?.id ?? null));
    } catch (err) {
      setKbs((cur) => cur ?? []);
      notify(errorText(err), true);
    } finally {
      listLoading.current = false;
    }
  }, [notify]);

  usePolling(loadKbs, 15000);

  useEffect(() => {
    if (!route || !kbs) return undefined;
    let live = true;
    const list = async (kbId: string, q?: string) =>
      (await rpc.call<{ items: DocumentItem[] }>('docs.list', { kb_id: kbId, q, limit: 200, include_summary: false })).items;
    resolveKbRoute(route, kbs, list)
      .then((found) => {
        if (!live) return;
        if (!found.kb) {
          notify(route.kbName ? `找不到知识库「${route.kbName}」` : '找不到这个知识库', true);
          followed();
          return;
        }
        // as choosing the knowledge base in the tree, then the document where it sits (openInTree)
        setCreating(false);
        setSelected(found.kb);
        setFolder('');
        setOpenDoc(null);
        setOpenPlace(null);
        setTab('files');
        setSearchText('');
        setSearchQuery('');
        if (!found.doc) {
          if (route.title) notify(`知识库里找不到「${route.title}」`, true);
          followed();
          return;
        }
        const target = kbs.find((k) => k.id === found.kb) ?? null;
        const docId = found.doc;
        return rpc.call<DocumentItem>('docs.get', { doc_id: docId }).then((doc) => {
          if (!live) return;
          setFolder(offers(target, 'folders') ? normFolder(doc.folder_path) : '');
          setOpenPlace(found.focus ? { docId: doc.id, focus: found.focus } : null);
          setOpenDoc(doc.id);
          followed();
        });
      })
      .catch((err) => {
        if (!live) return;
        notify(errorText(err), true);
        followed();
      });
    return () => {
      live = false;
    };
  }, [route, kbs, notify, followed]);

  const listedKb = useMemo(() => kbs?.find((k) => k.id === selected) ?? null, [kbs, selected]);
  const folders = useKbSnapshot(listedKb);
  const kb = folders.kb;
  const manyBackends = (backends?.length ?? 0) > 1;
  const native = nativeConfig(kb);
  // what the knowledge base's backend declares (contract section 9) decides the extra tabs and buttons
  const backend = backends?.find((b) => b.id === kb?.backend?.id);
  const kbActions = declaredActions(backend, kb, 'kb');
  const kbViews = declaredViews(backend, kb, 'kb');
  const jobs = useJobs(kb, loadKbs);
  const available = (t: Tab) =>
    t === 'wiki' ? has(kb, 'wiki.read') : t === 'jobs' ? offers(kb, 'jobs') : t.startsWith('view:') ? kbViews.some((v) => `view:${v.id}` === t) : true;
  const shownTab: Tab = available(tab) ? tab : 'files';
  const scope = useMemo(() => (kb ? { kb, backend, refreshJobs: jobs.refresh } : null), [kb, backend, jobs.refresh]);

  const refreshAll = useCallback(() => {
    setReloadKey((k) => k + 1);
    void loadKbs();
    void folders.reload();
  }, [loadKbs, folders.reload]);
  const uploader = useUploader(kb, refreshAll);
  const tree = folders.available && uploader.uploads.length ? buildTree(folders.items, uploader.uploads) : folders.tree;
  const node = folder ? findFolder(tree, folder) : null;
  // A folder being uploaded exists in the tree before its first document reaches the backend.
  useEffect(() => {
    if (folder && folders.loaded && !node) setFolder('');
  }, [folder, folders.loaded, node]);

  const leaveSearch = () => {
    setSearchText('');
    setSearchQuery('');
  };
  const goKb = (id: string) => {
    setSelected(id);
    setFolder('');
    setOpenDoc(null);
    setTab('files');
    leaveSearch();
  };
  const goFolder = (path: string) => {
    setFolder(path);
    setOpenDoc(null);
    setTab('files');
    leaveSearch();
  };
  const openInTree = (doc: DocumentItem, place?: { focus?: Focus; chunkId?: string }) => {
    leaveSearch();
    setTab('files');
    setFolder(folders.available ? normFolder(doc.folder_path) : '');
    setOpenPlace(place ? { docId: doc.id, ...place } : null);
    setOpenDoc(doc.id);
  };

  const openInWiki = (slug: string) => {
    if (!kb) return;
    leaveSearch();
    setWikiPage({ kbId: kb.id, slug });
    setTab('wiki');
  };

  // a Wiki page's source document, opened where it sits in the tree
  const openDocById = async (docId: string) => {
    try {
      openInTree(await rpc.call<DocumentItem>('docs.get', { doc_id: docId }));
    } catch (err) {
      notify(errorText(err), true);
    }
  };

  const removeFolder = async (target: FolderNode) => {
    if (!kb || deletingFolder) return;
    const ok = await confirm({ title: '删除文件夹', message: `删除文件夹「${target.path}」及其中 ${target.documents} 个文档？删除后不可恢复。` });
    if (!ok) return;
    setDeletingFolder(target.path);
    notify('正在停止该文件夹的上传并删除文档…');
    let resume: (() => void) | undefined;
    try {
      resume = await uploader.pauseFolder(kb.id, target.path);
      await rpc.call('folders.delete', { kb_id: kb.id, path: target.path });
      notify('已删除');
      if (folder === target.path || folder.startsWith(`${target.path}/`)) setFolder('');
      refreshAll();
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      resume?.();
      setDeletingFolder(null);
    }
  };
  const folderMenu = (target: FolderNode) => [
    ...(kb && has(kb, 'ingest.file')
      ? [
          {
            label: '上传到这里',
            onSelect: () => {
              setTreeUpload(target.path);
              treeInput.current?.click();
            },
          },
        ]
      : []),
    ...(kb && offers(kb, 'folders.delete') ? [{ label: deletingFolder === target.path ? '正在删除…' : '删除文件夹', danger: true, disabled: Boolean(deletingFolder), onSelect: () => void removeFolder(target) }] : []),
  ];

  const canDrop = Boolean(kb && has(kb, 'ingest.file') && shownTab === 'files' && !searchQuery);
  // while searching, the tree marks the folders the hits are in and opens them
  const hitMap = useMemo(() => (searchQuery && searchHits ? hitFolders(searchHits) : null), [searchQuery, searchHits]);
  const folderLabel = kb ? [kb.name, ...(folder ? folder.split('/') : [])].join(' / ') : '';

  return (
    <div className="app">
      <KbTree
        kbs={kbs?.map((item) => item.id === kb?.id ? kb : item) ?? null}
        selectedKb={selected}
        folder={folder || null}
        tree={tree}
        manyBackends={manyBackends}
        connected={connected}
        unavailable={unavailable}
        onSelectKb={goKb}
        onSelectFolder={goFolder}
        onCreate={() => setCreating(true)}
        onParsers={() => setParsersOpen(true)}
        folderMenu={folderMenu}
        reveal={hitMap ? [...hitMap.counts.keys()] : ancestors(folder)}
        hits={hitMap}
      />

      <KbScopeContext.Provider value={scope}>
        <main
          className="main"
          onDragOver={(e) => {
            if (!canDrop || !e.dataTransfer.types.includes('Files')) return;
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={(e) => {
            if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false);
          }}
          onDrop={(e) => {
            if (!canDrop) return;
            e.preventDefault();
            setDragging(false);
            if (e.dataTransfer.files.length) void uploader.start(e.dataTransfer.files, folder);
          }}
        >
          {!kb ? (
            <Empty
              icon={<Database size={40} />}
              title={kbs && kbs.length === 0 ? '先建一个知识库' : '选择一个知识库'}
              hint="上传文档后会自动解析、切分并建立索引，Swarm 的 agent 可以通过 MCP 检索这些内容。"
              action={
                <Button variant="primary" icon={<Plus size={14} />} onClick={() => setCreating(true)}>
                  新建知识库
                </Button>
              }
            />
          ) : (
            <>
              <div className="main-head">
                <div className="main-title-row">
                  <div style={{ minWidth: 0 }}>
                    <h1 className="main-title">
                      {kb.name}
                      {manyBackends && kb.backend ? <span className="kb-backend-tag">{kb.backend.label}</span> : null}
                    </h1>
                    {kb.description ? <div className="main-desc">{kb.description}</div> : null}
                  </div>
                  {kbActions.length ? <KbMoreMenu actions={kbActions} kbId={kb.id} onDone={loadKbs} /> : null}
                </div>
                <div className="main-nav">
                  <Tabs<Tab>
                    value={searchQuery ? ('' as Tab) : shownTab}
                    onChange={(t) => {
                      setTab(t);
                      leaveSearch();
                    }}
                    items={[
                      { key: 'files', label: '文件' },
                      ...(has(kb, 'wiki.read') ? [{ key: 'wiki' as const, label: 'Wiki' }] : []),
                      ...kbViews.map((v) => ({ key: `view:${v.id}` as Tab, label: v.label })),
                      ...(offers(kb, 'jobs')
                        ? [{ key: 'jobs' as const, label: '任务', extra: jobs.running ? <Badge tone="info">{jobs.running}</Badge> : undefined }]
                        : []),
                      { key: 'settings', label: '设置' },
                    ]}
                  />
                  <div className="main-nav-tools">
                    <label className={`search-input ${searchQuery ? 'search-input-active' : ''}`}>
                      <Search size={15} />
                      <input
                        placeholder="检索测试"
                        value={searchText}
                        onChange={(e) => setSearchText(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') setSearchQuery(searchText.trim());
                          if (e.key === 'Escape') leaveSearch();
                        }}
                        aria-label="检索测试：输入问题后回车"
                      />
                      {searchText || searchQuery ? (
                        <button className="icon-btn" title="退出检索" onClick={leaveSearch}>
                          <X size={14} />
                        </button>
                      ) : null}
                    </label>
                    <UploadMenu kb={kb} folder={folder} folderLabel={folderLabel} uploader={uploader} onImported={refreshAll} />
                  </div>
                </div>
              </div>
              <div className="main-body">
                {searchQuery ? (
                  <SearchTab key={kb.id} kb={kb} query={searchQuery} onOpenInTree={openInTree} onOpenWiki={openInWiki} onHits={setSearchHits} />
                ) : (
                  <>
                    {shownTab === 'files' ? (
                      <FilesTab
                        key={kb.id}
                        pages={documentPages}
                        kb={kb}
                        folder={folder}
                        tree={tree}
                        uploads={uploader.uploads}
                        node={node}
                        foldersAvailable={folders.available}
                        openDoc={openDoc}
                        onOpenDoc={setOpenDoc}
                        onSelectFolder={goFolder}
                        onChanged={refreshAll}
                        reloadKey={reloadKey}
                        openPlace={openPlace && openPlace.docId === openDoc ? openPlace : null}
                        emptyAction={<UploadMenu variant="empty" kb={kb} folder={folder} folderLabel={folderLabel} uploader={uploader} onImported={refreshAll} />}
                      />
                    ) : null}
                    {shownTab === 'wiki' ? (
                      <WikiTab
                        key={kb.id}
                        kb={kb}
                        initialSlug={wikiPage?.kbId === kb.id ? wikiPage.slug : undefined}
                        onOpenSettings={() => setTab('settings')}
                        onOpenDoc={(id) => void openDocById(id)}
                      />
                    ) : null}
                    {kbViews
                      .filter((v) => shownTab === `view:${v.id}`)
                      .map((v) => (
                        <ViewPane key={`${kb.id}:${v.id}`} view={v} target={{ kb_id: kb.id }} />
                      ))}
                    {shownTab === 'jobs' ? <JobsTab key={kb.id} kb={kb} backend={backend} jobs={jobs} /> : null}
                    {shownTab === 'settings' && !native ? (
                      <GenericSettings
                        // remounted once the backend's schema arrives, so its defaults fill the form
                        key={`${kb.id}:${Boolean(backends?.find((b) => b.id === kb.backend?.id)?.config_schema)}`}
                        kb={kb}
                        backend={backends?.find((b) => b.id === kb.backend?.id)}
                        onSaved={() => {
                          forgetWiki(kb.id);
                          refreshAll();
                        }}
                        onDeleted={async () => {
                          // land on the next knowledge base's files, never on its settings (delete button)
                          setTab('files');
                          setSelected(null);
                          await loadKbs();
                        }}
                      />
                    ) : null}
                    {shownTab === 'settings' && native ? (
                      <SettingsTab
                        key={kb.id}
                        kb={kb}
                        onSaved={() => {
                          forgetWiki(kb.id);
                          refreshAll();
                        }}
                        onDeleted={async () => {
                          // land on the next knowledge base's files, never on its settings (delete button)
                          setTab('files');
                          setSelected(null);
                          await loadKbs();
                        }}
                      />
                    ) : null}
                  </>
                )}
              </div>
              {dragging ? (
                <div className="drop-layer">
                  <div className="drop-card">
                    <Upload size={22} />
                    <div className="drop-card-title">松开上传到「{folderLabel}」</div>
                    <div className="drop-layer-hint">{uploader.hint}</div>
                  </div>
                </div>
              ) : null}
            </>
          )}
        </main>
      </KbScopeContext.Provider>

      <UploadTray uploader={uploader} />
      <input
        ref={treeInput}
        type="file"
        multiple
        accept={uploader.accept}
        hidden
        onChange={(e) => {
          if (e.target.files?.length && treeUpload !== null) void uploader.start(e.target.files, treeUpload);
          e.target.value = '';
          setTreeUpload(null);
        }}
      />
      {parsersOpen ? <ParserSettings onClose={() => setParsersOpen(false)} /> : null}
      {creating ? (
        <CreateKbModal
          onClose={() => setCreating(false)}
          onCreated={async (created) => {
            setCreating(false);
            await loadKbs();
            goKb(created.id);
          }}
        />
      ) : null}
    </div>
  );
}

export default function App() {
  return (
    <ToastProvider>
      <ConfirmProvider>
        <Shell />
      </ConfirmProvider>
    </ToastProvider>
  );
}
