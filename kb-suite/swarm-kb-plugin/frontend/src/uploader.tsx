// Uploading into a knowledge base folder: the 上传 menu, the tray of running uploads, the import dialogs.
import { ChevronDown, FileText, FolderUp, Globe, Minus, Plus, Settings2, Type, Upload } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { FILE_GROUPS } from './KbConfigForm';
import { has, nativeConfig, useBackends } from './backend';
import { unsupportedType } from './fileTypes';
import { parentUploadFolder } from './folderUpload';
import { joinFolder } from './folders';
import { useConfigMeta } from './meta';
import { rpc } from './rpc';
import { errorText, useToast } from './toast';
import type { KnowledgeBase } from './types';
import { ACCEPT, MAX_FILE_MB, uploadFile, UploadResultUnknown, type ProcessOverrides } from './upload';
import { fileTypeSummary, stepNumber, uploadTargetLabel, uploadTypeTag } from './uploadHelpers';
import { Badge, Button, Field, Modal, Spinner, Switch } from './ui';

type Tri = 'inherit' | 'on' | 'off';
const triOf = (v: unknown): Tri => (v === true ? 'on' : v === false ? 'off' : 'inherit');

function TriSegment({ label, value, onChange, base }: { label: string; value: Tri; onChange: (v: Tri) => void; base: boolean }) {
  const options: [Tri, string][] = [
    ['inherit', `跟随（${base ? '开' : '关'}）`],
    ['on', '开启'],
    ['off', '关闭'],
  ];
  return (
    <div className="field">
      <span className="field-label">{label}</span>
      <div className="seg" role="radiogroup" aria-label={label}>
        {options.map(([key, text]) => (
          <button
            key={key}
            type="button"
            role="radio"
            aria-checked={value === key}
            className={`seg-item ${value === key ? 'seg-item-on' : ''}`}
            onClick={() => onChange(key)}
          >
            {text}
          </button>
        ))}
      </div>
    </div>
  );
}

function Stepper({
  label,
  value,
  onChange,
  min,
  max,
  step = 1,
}: {
  label: string;
  value: number;
  onChange: (value: number) => void;
  min?: number;
  max?: number;
  step?: number;
}) {
  return (
    <div className="field">
      <span className="field-label">{label}</span>
      <div className="stepper">
        <input
          className="stepper-input num"
          type="number"
          aria-label={label}
          value={Number.isFinite(value) ? value : ''}
          min={min}
          max={max}
          step={step}
          onChange={(e) => onChange(e.target.value === '' ? Number.NaN : Number(e.target.value))}
        />
        <button
          type="button"
          className="icon-btn"
          aria-label="减少"
          disabled={min !== undefined && value <= min}
          onClick={() => onChange(stepNumber(value, -step, min, max))}
        >
          <Minus size={14} />
        </button>
        <button
          type="button"
          className="icon-btn"
          aria-label="增加"
          disabled={max !== undefined && value >= max}
          onClick={() => onChange(stepNumber(value, step, min, max))}
        >
          <Plus size={14} />
        </button>
      </div>
    </div>
  );
}

function UploadOptionsModal({
  kb,
  value,
  onClose,
  onSave,
}: {
  kb: KnowledgeBase;
  value: ProcessOverrides | null;
  onClose: () => void;
  onSave: (v: ProcessOverrides | null) => void;
}) {
  const meta = useConfigMeta(nativeConfig(kb) ? kb.backend?.id ?? '' : null);
  const cfg = kb.config;
  const v = value ?? {};
  const [chunkSize, setChunkSize] = useState<number>(Number(v.chunking?.chunk_size ?? cfg.chunking.chunk_size));
  const [overlap, setOverlap] = useState<number>(Number(v.chunking?.chunk_overlap ?? cfg.chunking.chunk_overlap));
  const [customChunk, setCustomChunk] = useState(!!v.chunking);
  const [summary, setSummary] = useState<Tri>(triOf(v.summary?.enabled));
  const [questions, setQuestions] = useState<Tri>(triOf(v.questions?.enabled));
  const [count, setCount] = useState<number>(Number(v.questions?.count ?? cfg.questions.count));
  const [wiki, setWiki] = useState<Tri>(triOf(v.wiki?.enabled));
  const [rules, setRules] = useState<Record<string, string>>((v.parsing?.engine_rules as Record<string, string>) ?? {});
  const engines = (meta?.parser_engines ?? []).filter((e) => e.available);

  const build = (): ProcessOverrides | null => {
    const out: ProcessOverrides = {};
    if (customChunk) out.chunking = { chunk_size: chunkSize, chunk_overlap: overlap };
    if (summary !== 'inherit') out.summary = { enabled: summary === 'on' };
    if (questions !== 'inherit' || count !== cfg.questions.count) {
      out.questions = { ...(questions !== 'inherit' ? { enabled: questions === 'on' } : {}), count };
    }
    if (wiki !== 'inherit') out.wiki = { enabled: wiki === 'on' };
    if (Object.keys(rules).length) out.parsing = { engine_rules: rules };
    return Object.keys(out).length ? out : null;
  };

  return (
    <Modal
      title="上传选项"
      width={620}
      onClose={onClose}
      footer={
        <>
          <Button onClick={() => onSave(null)}>全部跟随知识库</Button>
          <Button variant="primary" onClick={() => onSave(build())}>
            应用到之后的上传
          </Button>
        </>
      }
    >
      <div className="field-hint" style={{ marginBottom: 12 }}>
        只对这次打开页面后上传、导入的文档生效，覆盖知识库设置里的对应项；文档详情的「解析信息」里能看到用了哪些自定义项。
      </div>
      <Switch checked={customChunk} onChange={setCustomChunk} label="自定义分块" />
      {customChunk ? (
        <div className="row">
          <Stepper label="分块大小" min={100} max={4000} step={50} value={chunkSize} onChange={setChunkSize} />
          <Stepper label="分块重叠" min={0} max={Math.floor(chunkSize / 2)} step={10} value={overlap} onChange={setOverlap} />
        </div>
      ) : null}
      <div className="row">
        <TriSegment label="生成摘要" value={summary} onChange={setSummary} base={cfg.summary.enabled} />
        <TriSegment label="Wiki" value={wiki} onChange={setWiki} base={cfg.wiki.enabled} />
      </div>
      <div className="row">
        <TriSegment label="AI 问题生成" value={questions} onChange={setQuestions} base={cfg.questions.enabled} />
        <Stepper label="每个分块的问题数" min={1} max={10} value={count} onChange={setCount} />
      </div>
      <Field label="解析引擎">
        <div className="engine-grid">
          {FILE_GROUPS.slice(0, 5).map((g) => (
            <label key={g.label} className="engine-cell">
              <span>{g.label}</span>
              <select
                className="select"
                value={rules[g.types[0]] ?? 'inherit'}
                onChange={(e) =>
                  setRules((cur) => {
                    const next = { ...cur };
                    for (const t of g.types) {
                      if (e.target.value === 'inherit') delete next[t];
                      else next[t] = e.target.value;
                    }
                    return next;
                  })
                }
              >
                <option value="inherit">跟随知识库</option>
                <option value="auto">自动</option>
                {engines
                  .filter((en) => g.types.some((t) => en.file_types.includes(t)))
                  .map((en) => (
                    <option key={en.name} value={en.name}>
                      {en.name}
                    </option>
                  ))}
              </select>
            </label>
          ))}
        </div>
      </Field>
    </Modal>
  );
}

function UrlModal({ kbId, folder, overrides, onClose, onDone }: { kbId: string; folder: string; overrides: ProcessOverrides | null; onClose: () => void; onDone: () => void }) {
  const notify = useToast();
  const [url, setUrl] = useState('');
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    try {
      await rpc.call('docs.url', { kb_id: kbId, url: url.trim(), folder_path: folder || undefined, process_overrides: overrides ?? undefined });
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

function TextModal({ kbId, folder, overrides, onClose, onDone }: { kbId: string; folder: string; overrides: ProcessOverrides | null; onClose: () => void; onDone: () => void }) {
  const notify = useToast();
  const [title, setTitle] = useState('');
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    try {
      await rpc.call('docs.text', { kb_id: kbId, title: title.trim(), text, folder_path: folder || undefined, process_overrides: overrides ?? undefined });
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

export type UploadState = { id: number; name: string; progress: number; error?: string; unconfirmed?: boolean; done?: boolean };

export interface Uploader {
  uploads: UploadState[];
  dismiss: (id: number) => void;
  /** files go into ``folder``; a folder selection keeps its subfolders below it */
  start: (files: FileList | File[], folder: string, fromFolder?: boolean) => Promise<void>;
  folderBusy: boolean;
  overrides: ProcessOverrides | null;
  setOverrides: (v: ProcessOverrides | null) => void;
  accept: string;
  hint: string;
}

/** Uploads of one knowledge base; ``onUploaded`` runs as files arrive so lists and counts follow. */
export function useUploader(kb: KnowledgeBase | null, onUploaded: () => void): Uploader {
  const notify = useToast();
  const [uploads, setUploads] = useState<UploadState[]>([]);
  const [folderBusy, setFolderBusy] = useState(false);
  const [overrides, setOverrides] = useState<ProcessOverrides | null>(null);
  const seq = useRef(0);
  const uploaded = useRef(onUploaded);
  uploaded.current = onUploaded;
  // a backend behind kb-gateway declares its own file types and size limit
  const backend = useBackends()?.find((b) => b.id === kb?.backend?.id);
  const accept = backend?.file_types.length ? backend.file_types.map((t) => `.${t}`).join(',') : ACCEPT;
  const maxMb = backend?.limits.max_upload_mb || MAX_FILE_MB;
  const hint = fileTypeSummary(backend?.file_types, maxMb);

  useEffect(() => {
    setUploads([]);
    setOverrides(null);
  }, [kb?.id]);

  const start = useCallback(
    async (files: FileList | File[], folder: string, fromFolder = false) => {
      const list = Array.from(files);
      if (!kb || !list.length || (fromFolder && folderBusy)) return;
      if (fromFolder) setFolderBusy(true);
      let ok = 0;
      let unknown = 0;
      for (const file of list) {
        const id = ++seq.current;
        const name = (fromFolder && file.webkitRelativePath) || file.name;
        setUploads((cur) => [...cur, { id, name, progress: 0 }]);
        try {
          const target = fromFolder ? joinFolder(folder, parentUploadFolder(file)) : folder;
          const refused = unsupportedType(file.name, backend?.file_types);
          if (refused) throw new Error(refused);
          await uploadFile(
            kb.id,
            file,
            (ratio) => setUploads((cur) => cur.map((u) => (u.id === id ? { ...u, progress: ratio } : u))),
            overrides,
            maxMb,
            target || undefined,
          );
          ok++;
          setUploads((cur) => cur.map((u) => (u.id === id ? { ...u, progress: 1, done: true } : u)));
          window.setTimeout(() => setUploads((cur) => cur.filter((u) => u.id !== id)), 4000);
        } catch (err) {
          const pending = err instanceof UploadResultUnknown;
          if (pending) unknown++;
          setUploads((cur) => cur.map((u) => (u.id === id ? { ...u, error: errorText(err), unconfirmed: pending } : u)));
        }
        if (!fromFolder) uploaded.current();
      }
      if (fromFolder) {
        setFolderBusy(false);
        const failed = list.length - ok - unknown;
        notify(`文件夹上传结束：已上传 ${ok} 个，失败 ${failed} 个${unknown ? `，待核对 ${unknown} 个` : ''}`, failed + unknown > 0);
        if (ok || unknown) uploaded.current();
      }
    },
    [kb, folderBusy, backend?.file_types, overrides, maxMb, notify],
  );

  const dismiss = useCallback((id: number) => setUploads((cur) => cur.filter((u) => u.id !== id)), []);
  return { uploads, dismiss, start, folderBusy, overrides, setOverrides, accept, hint };
}

/** The 上传 button: choose files or a folder, import a page, paste text, upload options. */
export function UploadMenu({
  kb,
  folder,
  folderLabel,
  uploader,
  onImported,
}: {
  kb: KnowledgeBase;
  folder: string;
  folderLabel: string;
  uploader: Uploader;
  onImported: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [modal, setModal] = useState<'url' | 'text' | 'options' | null>(null);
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
  const pick = (action: () => void) => {
    setOpen(false);
    action();
  };
  return (
    <div className="upload-menu" ref={ref}>
      <Button variant="primary" icon={<Upload size={14} />} aria-expanded={open} aria-haspopup="menu" onClick={() => setOpen(!open)}>
        上传
        <ChevronDown size={13} className="menu-caret" />
      </Button>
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
          {nativeConfig(kb) ? (
            <>
              <div className="upload-pop-sep" />
              <button type="button" role="menuitem" className="upload-pop-item" onClick={() => pick(() => setModal('options'))}>
                <Settings2 size={15} />
                上传选项
                {uploader.overrides ? <span className="upload-pop-tag">已自定义</span> : null}
              </button>
            </>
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
      {modal === 'options' ? (
        <UploadOptionsModal
          kb={kb}
          value={uploader.overrides}
          onClose={() => setModal(null)}
          onSave={(v) => {
            uploader.setOverrides(v);
            setModal(null);
          }}
        />
      ) : null}
      {modal === 'url' ? (
        <UrlModal
          kbId={kb.id}
          folder={folder}
          overrides={uploader.overrides}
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
          overrides={uploader.overrides}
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
                    <span className={u.unconfirmed ? 'upload-tray-warn' : 'upload-tray-bad'} title={u.error}>
                      {u.unconfirmed ? '待核对' : u.error}
                    </span>
                    <button className="link-btn upload-tray-remove" onClick={() => dismiss(u.id)}>
                      移除
                    </button>
                  </>
                ) : u.done ? (
                  <Badge tone="success">已上传</Badge>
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
