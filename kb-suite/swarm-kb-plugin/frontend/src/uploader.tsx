// Uploading into a knowledge base folder: the 上传 menu, the tray of running uploads, the import dialogs.
import { ChevronDown, File, FileText, Folder, FolderUp, Globe, Type, Upload } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { has, useBackends } from './backend';
import { unsupportedType } from './fileTypes';
import { parentUploadFolder } from './folderUpload';
import { joinFolder } from './folders';
import { rpc, RpcError } from './rpc';
import { errorText, useToast } from './toast';
import type { KnowledgeBase } from './types';
import { ACCEPT, MAX_FILE_MB, uploadFile, UploadResultUnknown } from './upload';
import { fileTypeSummary, uploadTargetLabel, uploadTypeTag } from './uploadHelpers';
import { UploadCancelled, UploadQueue } from './uploadQueue';
import { Badge, Button, Field, Modal, Spinner } from './ui';

function UrlModal({ kbId, folder, onClose, onDone }: { kbId: string; folder: string; onClose: () => void; onDone: () => void }) {
  const notify = useToast();
  const [url, setUrl] = useState('');
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    try {
      await rpc.call('docs.url', { kb_id: kbId, url: url.trim(), folder_path: folder || undefined });
      notify('已加入解析队列');
      onDone();
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal
      title="导入网页"
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>取消</Button>
          <Button variant="primary" disabled={!/^https?:\/\//.test(url.trim()) || busy} onClick={submit}>
            导入
          </Button>
        </>
      }
    >
      <Field label="网址" hint="由解析服务抓取页面正文。">
        <input className="input" autoFocus placeholder="https://" value={url} onChange={(e) => setUrl(e.target.value)} />
      </Field>
    </Modal>
  );
}

function TextModal({ kbId, folder, onClose, onDone }: { kbId: string; folder: string; onClose: () => void; onDone: () => void }) {
  const notify = useToast();
  const [title, setTitle] = useState('');
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    try {
      await rpc.call('docs.text', { kb_id: kbId, title: title.trim(), text, folder_path: folder || undefined });
      notify('已加入解析队列');
      onDone();
    } catch (err) {
      notify(errorText(err), true);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal
      title="粘贴文本"
      width={620}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>取消</Button>
          <Button variant="primary" disabled={!text.trim() || busy} onClick={submit}>
            保存
          </Button>
        </>
      }
    >
      <Field label="标题">
        <input className="input" value={title} onChange={(e) => setTitle(e.target.value)} />
      </Field>
      <Field label="内容" hint="支持 Markdown。">
        <textarea className="textarea" style={{ minHeight: 240 }} value={text} onChange={(e) => setText(e.target.value)} />
      </Field>
    </Modal>
  );
}

export type UploadState = {
  id: number; kbId: string; name: string; fileName: string; folder: string; startedAt: string;
  progress: number; waiting: boolean; docId?: string; error?: string; unconfirmed?: boolean; cancelled?: boolean; done?: boolean;
};

export interface Uploader {
  uploads: UploadState[];
  dismiss: (id: number) => void;
  /** files go into ``folder``; a folder selection keeps its subfolders below it */
  start: (files: FileList | File[], folder: string, fromFolder?: boolean) => Promise<void>;
  pauseFolder: (kbId: string, folder: string) => Promise<() => void>;
  folderBusy: boolean;
  accept: string;
  hint: string;
}

/** Uploads of one knowledge base; ``onUploaded`` runs as files arrive so lists and counts follow. */
export function useUploader(kb: KnowledgeBase | null, onUploaded: () => void, libraries: KnowledgeBase[] | null): Uploader {
  const notify = useToast();
  // In-memory for this plugin session. Switching bases only changes the visible queue.
  const [allUploads, setUploads] = useState<UploadState[]>([]);
  const uploads = allUploads.filter((item) => item.kbId === kb?.id && has(kb, 'ingest.file'));
  const [folderBusy, setFolderBusy] = useState(false);
  const seq = useRef(0);
  const queue = useRef(new UploadQueue());
  const folderBatch = useRef(false);
  const currentKb = useRef(kb?.id);
  currentKb.current = kb?.id;
  const uploaded = useRef(onUploaded);
  uploaded.current = onUploaded;
  // a backend behind kb-gateway declares its own file types and size limit
  const backend = useBackends()?.find((b) => b.id === kb?.backend?.id);
  const accept = backend?.file_types.length ? backend.file_types.map((t) => `.${t}`).join(',') : ACCEPT;
  const ojw = kb?.backend?.type === 'ojw-knora';
  const maxMb = backend?.limits.max_upload_mb || (ojw ? 500 : MAX_FILE_MB);
  const hint = fileTypeSummary(backend?.file_types, maxMb);

  const start = useCallback(
    async (files: FileList | File[], folder: string, fromFolder = false) => {
      const list = Array.from(files);
      if (!kb || !has(kb, 'ingest.file') || !list.length || (fromFolder && folderBatch.current)) return;
      const batchId = `${Date.now().toString(36)}-${++seq.current}-${Math.random().toString(36).slice(2)}`;
      let entries;
      try {
        entries = list.map((file) => ({ file, target: fromFolder ? joinFolder(folder, parentUploadFolder(file)) : folder }))
          .map((entry) => ({ ...entry, task: queue.current.add(kb.id, entry.target), id: ++seq.current }));
      } catch (err) {
        notify(errorText(err), true);
        return;
      }
      if (fromFolder) {
        folderBatch.current = true;
        setFolderBusy(true);
      }
      const startedAt = new Date().toISOString();
      const pending = entries.map(({ file, target, id }) => ({
        kbId: kb.id, id, name: (fromFolder && file.webkitRelativePath) || file.name, fileName: file.name,
        folder: target, startedAt, progress: 0, waiting: true,
      }));
      setUploads((cur) => [...cur, ...pending]);
      const update = (id: number, fields: Partial<UploadState>) =>
        setUploads((cur) => cur.map((item) => item.id === id ? { ...item, ...fields } : item));
      const markCancelled = (id: number) => update(id, { error: '已取消上传', cancelled: true, unconfirmed: false });
      let ok = 0;
      let unknown = 0;
      let cancelled = 0;
      let lastRefresh = 0;
      const cancelledFolders = new Set<string>();
      const processEntry = async ({ file, target, task, id }: typeof entries[number]) => {
        if (task.signal.aborted || cancelledFolders.has(target)) {
          cancelled++;
          markCancelled(id);
          // Release entries skipped after another page cancelled this upload batch.
          await task.run(async () => undefined).catch(() => {});
          return;
        }
        update(id, { waiting: false });
        const showCancelled = () => markCancelled(id);
        task.signal.addEventListener('abort', showCancelled, { once: true });
        try {
          const doc = await task.run(async (signal) => {
            const refused = unsupportedType(file.name, backend?.file_types, backend?.features.includes('media.settings'),
              backend?.features.includes('mineru.settings'));
            if (refused) throw new Error(refused);
            return uploadFile(
              kb.id,
              file,
              (ratio) => update(id, { progress: ratio }),
              maxMb,
              target || undefined,
              signal,
              batchId,
              ojw,
            );
          });
          ok++;
          update(id, { progress: 1, done: true, docId: doc.id });
          window.setTimeout(() => setUploads((cur) => cur.filter((u) => u.id !== id)), 10000);
        } catch (err) {
          const pending = err instanceof UploadResultUnknown;
          const stopped = err instanceof UploadCancelled || (err instanceof RpcError && err.code === 'upload_cancelled');
          if (pending) unknown++;
          if (stopped) {
            cancelled++;
            cancelledFolders.add(target);
          }
          update(id, { error: errorText(err), unconfirmed: pending, cancelled: stopped });
        } finally {
          task.signal.removeEventListener('abort', showCancelled);
        }
        if (currentKb.current === kb.id && (!fromFolder || Date.now() - lastRefresh >= 2000)) {
          lastRefresh = Date.now();
          uploaded.current();
        }
      };
      let next = 0;
      const worker = async () => {
        while (next < entries.length) await processEntry(entries[next++]);
      };
      await Promise.all(Array.from({ length: Math.min(entries.length, ojw ? 3 : 1) }, worker));
      if (fromFolder) {
        folderBatch.current = false;
        setFolderBusy(false);
        const failed = list.length - ok - unknown - cancelled;
        notify(`文件夹上传结束：已上传 ${ok} 个，失败 ${failed} 个${cancelled ? `，已取消 ${cancelled} 个` : ''}${unknown ? `，待核对 ${unknown} 个` : ''}`, failed + unknown > 0);
        if ((ok || unknown) && currentKb.current === kb.id) uploaded.current();
      }
    },
    [kb, backend?.file_types, backend?.features, ojw, maxMb, notify],
  );

  const dismiss = useCallback((id: number) => setUploads((cur) => cur.filter((u) => u.id !== id)), []);
  const pauseFolder = useCallback((kbId: string, folder: string) => {
    const resume = queue.current.pause(kbId, folder);
    setUploads((cur) => cur.filter((u) => u.kbId !== kbId || (folder && u.folder !== folder && !u.folder.startsWith(folder + '/'))));
    return resume;
  }, []);
  useEffect(() => {
    if (!rpc.enterprise || !libraries || !allUploads.length) return;
    const writable = new Set(libraries.filter((item) => has(item, 'ingest.file')).map((item) => item.id));
    for (const id of new Set(allUploads.map((upload) => upload.kbId))) {
      if (!writable.has(id)) void pauseFolder(id, '').then((resume) => resume());
    }
  }, [allUploads, libraries, pauseFolder]);
  return { uploads, dismiss, start, pauseFolder, folderBusy, accept, hint };
}

/** The 上传 button: choose files or a folder, import a page, paste text, upload options. */
export function UploadMenu({
  kb,
  folder,
  folderLabel,
  uploader,
  onImported,
  variant = 'menu',
}: {
  kb: KnowledgeBase;
  folder: string;
  folderLabel: string;
  uploader: Uploader;
  onImported: () => void;
  variant?: 'menu' | 'empty';
}) {
  const [open, setOpen] = useState(false);
  const [modal, setModal] = useState<'url' | 'text' | null>(null);
  const ref = useRef<HTMLDivElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const canPickFolder = 'webkitdirectory' in HTMLInputElement.prototype;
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
  if (!has(kb, 'ingest.file') && !has(kb, 'ingest.url') && !has(kb, 'ingest.text')) return null;
  if (variant === 'empty' && !has(kb, 'ingest.file')) return null;
  const pick = (action: () => void) => {
    setOpen(false);
    action();
  };
  return (
    <div className={variant === 'empty' ? 'empty-upload-actions' : 'upload-menu'} ref={ref}>
      {variant === 'empty' ? (
        <>
          <Button type="button" className="empty-upload-button" icon={<File size={16} />} onClick={() => fileInput.current?.click()}>
            选择文件
          </Button>
          {canPickFolder ? (
            <Button
              type="button"
              variant="primary"
              className="empty-upload-button"
              icon={<Folder size={16} />}
              disabled={uploader.folderBusy}
              title={uploader.folderBusy ? '文件夹正在上传' : undefined}
              onClick={() => folderInput.current?.click()}
            >
              选择文件夹
            </Button>
          ) : null}
        </>
      ) : (
        <Button variant="primary" icon={<Upload size={14} />} aria-expanded={open} aria-haspopup="menu" onClick={() => setOpen(!open)}>
          上传
          <ChevronDown size={13} className="menu-caret" />
        </Button>
      )}
      {open ? (
        <div className="upload-pop" role="menu">
          <div className="upload-pop-head" title={folderLabel}>
            上传到「{uploadTargetLabel(kb.name, folder)}」
          </div>
          {has(kb, 'ingest.file') ? (
            <button type="button" role="menuitem" className="upload-pop-item" onClick={() => pick(() => fileInput.current?.click())}>
              <FileText size={15} />
              选择文件
            </button>
          ) : null}
          {has(kb, 'ingest.file') && canPickFolder ? (
            <button
              type="button"
              role="menuitem"
              className="upload-pop-item"
              disabled={uploader.folderBusy}
              title={uploader.folderBusy ? '文件夹正在上传' : undefined}
              onClick={() => pick(() => folderInput.current?.click())}
            >
              <FolderUp size={15} />
              选择文件夹
            </button>
          ) : null}
          {has(kb, 'ingest.url') ? (
            <button type="button" role="menuitem" className="upload-pop-item" onClick={() => pick(() => setModal('url'))}>
              <Globe size={15} />
              导入网页
            </button>
          ) : null}
          {has(kb, 'ingest.text') ? (
            <button type="button" role="menuitem" className="upload-pop-item" onClick={() => pick(() => setModal('text'))}>
              <Type size={15} />
              粘贴文本
            </button>
          ) : null}
          {has(kb, 'ingest.file') ? <div className="upload-pop-foot">{uploader.hint}</div> : null}
        </div>
      ) : null}
      <input
        ref={fileInput}
        type="file"
        multiple
        accept={uploader.accept}
        hidden
        onChange={(e) => {
          if (e.target.files?.length) void uploader.start(e.target.files, folder);
          e.target.value = '';
        }}
      />
      <input
        ref={folderInput}
        type="file"
        {...{ webkitdirectory: '' }}
        hidden
        onChange={(e) => {
          if (e.currentTarget.files?.length) void uploader.start(e.currentTarget.files, folder, true);
          e.currentTarget.value = '';
        }}
      />
      {modal === 'url' ? (
        <UrlModal
          kbId={kb.id}
          folder={folder}
          onClose={() => setModal(null)}
          onDone={() => {
            setModal(null);
            onImported();
          }}
        />
      ) : null}
      {modal === 'text' ? (
        <TextModal
          kbId={kb.id}
          folder={folder}
          onClose={() => setModal(null)}
          onDone={() => {
            setModal(null);
            onImported();
          }}
        />
      ) : null}
    </div>
  );
}

/** Running and finished uploads, bottom right; failed ones stay until removed. */
export function UploadTray({ uploader }: { uploader: Uploader }) {
  const { uploads, dismiss } = uploader;
  const [collapsed, setCollapsed] = useState(false);
  if (!uploads.length) return null;
  const finished = uploads.filter((u) => u.done || u.error).length;
  return (
    <div className="upload-tray" aria-label="上传">
      <div className="upload-tray-head">
        <b>上传</b>
        <span className="muted num">
          {finished} / {uploads.length}
        </span>
        <span className="grow" />
        <button className="link-btn" onClick={() => setCollapsed(!collapsed)}>
          {collapsed ? '展开' : '收起'}
        </button>
      </div>
      {collapsed
        ? null
        : uploads.map((u) => {
            const tag = uploadTypeTag(u.name);
            const percent = Math.round(u.progress * 100);
            return (
              <div className="upload-tray-row" key={u.id}>
                <span className={`type-tag type-${tag.toLowerCase()}`}>{tag}</span>
                <span className="upload-tray-name" title={u.name}>
                  {u.name}
                </span>
                {u.error ? (
                  <>
                    {u.cancelled ? (
                      <span className="upload-tray-warn" title={u.error}>
                        已取消
                      </span>
                    ) : u.unconfirmed ? (
                      <span className="upload-tray-warn" title={u.error}>
                        待核对
                      </span>
                    ) : null}
                    <button className="link-btn upload-tray-remove" onClick={() => dismiss(u.id)}>
                      移除
                    </button>
                    {/* the reason on a line of its own, whole: it often says what to do */}
                    {u.unconfirmed || u.cancelled ? null : <span className="upload-tray-bad">{u.error}</span>}
                  </>
                ) : u.done ? (
                  <Badge tone="success">已上传</Badge>
                ) : u.waiting ? (
                  <span className="muted">待上传</span>
                ) : (
                  <>
                    {u.progress === 0 ? <Spinner size={11} /> : null}
                    <span className="progress" role="progressbar" aria-label={u.name} aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100}>
                      <span style={{ width: `${percent}%` }} />
                    </span>
                  </>
                )}
              </div>
            );
          })}
    </div>
  );
}
