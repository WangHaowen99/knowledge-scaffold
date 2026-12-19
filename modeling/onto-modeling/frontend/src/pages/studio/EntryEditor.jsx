// 条目编辑器（设计稿 studio-table 右栏）：结构化编辑、草稿自动暂存（ST-07）、提交三路结果（ST-08）、
// 放弃草稿、写入范围锁定条；「编辑原文（高级）」切到 RawEditor（F-02 / F-03）。
// 打开时总是读条目最新内容（develop !608 的「进入编辑前重读」），基于旧版本的草稿（stale）不自动载入；
// 暂存按顺序排队，慢的旧请求盖不掉新内容
import { Suspense, lazy, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { useApp, useProject } from '../../app/context.js';
import { navigate, pagePath } from '../../app/router.js';
import { toast } from '../../app/toast.jsx';
import { errorText, relativeTime } from '../../api/errors.js';
import { enqueueLatestDraftSave } from '../../lib/studioDraftQueue.js';
import { setWorkspaceDirty } from '../../lib/workspaceDirty.js';
import {
  Area, Button, Chip, Field, Icon, Inp, Modal, Note, cx, useOutside,
} from '../../ui/index.jsx';
import EvidencePicker from './EvidencePicker.jsx';
import RestoreInherited from './RestoreInherited.jsx';
import { inheritedRelation, inheritanceEditing } from './inheritanceEditing.js';
import InheritanceRecovery from './InheritanceRecovery.jsx';
import SourceChips, { useKnownMaterials } from './SourceChips.jsx';
import { KindChip, KindDot, LockBar, askAssistant, useLockCopy } from './parts.jsx';
import {
  CONFIDENCE_CHIP, STALE_DRAFT_TEXT, anchorChipLabel, commitSummary, fieldErrorMap, fieldTags, formFromEntry, hhmm, kindLabel,
  openDraft, planExternalSync, rejectSummary, resolutionLabel, sourceRefsIn, summarizeFormChanges,
} from './studioModel.js';

import { useDraftUpdate } from './useDraftUpdate.js';
import DraftConflictNote from './DraftConflictNote.jsx';

const AUTOSAVE_MS = 2000;
// 编辑原文带 CodeMirror，用到时再加载
const RawEditor = lazy(() => import('./RawEditor.jsx'));

function EvidenceInput({ field, cell, label: resolved, onChange, onPick, err }) {
  const [open, setOpen] = useState(false);
  const ref = useRef(null);
  if (field.expert_confirmed) {
    return (
      <div className="stt-evc" onClick={() => onChange({ expert_confirmed: false })} title="点一下取消专家确认">
        <Icon name="user" size={12} /><span className="ell grow">专家确认</span>
      </div>
    );
  }
  if (field.evidence_anchor) {
    const same = cell?.anchor === field.evidence_anchor;
    const label = same ? cell.label : resolved || anchorChipLabel(field.evidence_anchor);
    const scheme = same ? cell.scheme : field.evidence_anchor.split(':')[0];
    const [conf, tone] = (same && CONFIDENCE_CHIP[cell.confidence]) || [];
    return (
      <div className="stt-evc" data-ev={field.evidence_anchor}>
        <Icon name={scheme === 'db' ? 'db' : 'quote'} size={12} />
        <span className="ell grow">{label}</span>
        {conf ? <Chip tone={tone} sm>{conf}</Chip> : null}
      </div>
    );
  }
  return (
    <>
      <div ref={ref} className={cx('cell add', err && 'err')} onClick={() => setOpen((v) => !v)}>+ 补出处或专家确认</div>
      {open ? (
        <EvidencePicker
          anchorRef={ref}
          onClose={() => setOpen(false)}
          onPick={(anchor, label) => { setOpen(false); onPick(anchor, label); }}
          onExpert={() => { setOpen(false); onChange({ expert_confirmed: true }); }}
        />
      ) : null}
    </>
  );
}

function RelationPicker({ rows, exclude, onPick, disabled, describedBy }) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState('');
  const ref = useRef(null);
  useOutside(ref, () => setOpen(false), open);
  useEffect(() => { if (disabled) setOpen(false); }, [disabled]);
  const hits = rows.filter((r) => r.kind !== 'flowchart' && !exclude.includes(r.id) && (!q || r.name.includes(q) || r.key.includes(q))).slice(0, 12);
  return (
    <span className="stt-rel" ref={ref}>
      <button type="button" className="chip gray" disabled={disabled} aria-describedby={describedBy}
        aria-expanded={open && !disabled} onClick={() => setOpen((v) => !v)}><Icon name="plus" />添加关联</button>
      {open && !disabled ? (
        <div className="menu">
          <Inp icon="search" autoFocus placeholder="搜索条目名、Key" value={q} onChange={(e) => setQ(e.target.value)} />
          {hits.map((r) => (
            <button type="button" key={r.id} className="mi" onClick={() => { onPick(r); setOpen(false); setQ(''); }}>
              <KindDot kind={r.kind} size={8} /><span>{r.name}</span><span className="k">{kindLabel(r.kind)}</span>
            </button>
          ))}
          {!hits.length ? <div className="xs muted" style={{ padding: '6px 10px' }}>没有匹配的条目</div> : null}
        </div>
      ) : null}
    </span>
  );
}

// 数据来源：表名、数据库锚点，或「无」
function dsText(form, entry) {
  const ds = form.data_source || {};
  if (ds.kind === 'none') return '无';
  if (entry?.data_source?.value && entry.data_source.value === ds.value) return entry.data_source.label;
  return ds.value || '';
}
function parseDs(text) {
  const t = text.trim();
  if (!t || t === '无') return { kind: 'none' };
  if (/^db:/.test(t)) return { kind: 'anchor', value: t };
  return { kind: 'table', value: t };
}

function ResultNote({ result, pid }) {
  if (!result) return null;
  if (result.kind === 'pass') {
    return <Note tone="teal" icon="check"><b>检查通过，已直接保存为新版本 {result.version}</b>{result.summary ? `　${result.summary}` : ''}</Note>;
  }
  if (result.kind === 'fail') {
    return <Note tone="red" icon="alert"><b>没通过检查：</b>{result.summary || ''}</Note>;
  }
  return (
    <div className="note">
      <Icon name="sparkle" />
      <div className="grow">
        <b>已交给助手复核：</b>
        <ul style={{ paddingLeft: 18, marginTop: 4 }}>{result.points.map((p) => <li key={p}>{p}</li>)}</ul>
        <div className="mt8">
          <Button size="xs" icon="msg" onClick={() => navigate(pagePath('wb-l2', pid), result.cid ? { c: result.cid } : undefined)}>去对话里看</Button>
        </div>
      </div>
    </div>
  );
}

function resizeSectionTextarea(textarea) {
  if (!textarea) return;
  const maxHeight = Math.floor(window.innerHeight * 0.6);
  textarea.style.height = 'auto';
  textarea.style.height = `${Math.min(textarea.scrollHeight, maxHeight)}px`;
  textarea.style.overflowY = textarea.scrollHeight > maxHeight ? 'auto' : 'hidden';
}

function SectionField({ title, text, disabled, origin, known, entry, onChange }) {
  const hasSources = sourceRefsIn(text).length > 0;
  const [editorOpen, setEditorOpen] = useState(() => !hasSources);
  const areaRef = useRef(null);

  useEffect(() => {
    if (hasSources && !editorOpen) return;
    resizeSectionTextarea(areaRef.current?.querySelector('textarea'));
  }, [editorOpen, hasSources, text]);

  const area = (
    <div ref={areaRef}>
      <Area
        className="stt-section-area"
        disabled={disabled}
        value={text}
        aria-label={title}
        onChange={onChange}
        onInput={(event) => resizeSectionTextarea(event.currentTarget)}
        textareaStyle={{ height: 'auto', minHeight: 64, maxHeight: '60vh' }}
      />
    </div>
  );

  return (
    <Field label={title}>
      {hasSources ? (
        <>
          <SourceChips text={text} origin={origin} known={known} entry={entry} />
          <details className="stt-source-editor" open={editorOpen}
            onToggle={(event) => setEditorOpen(event.currentTarget.open)}>
            <summary><Icon name="edit" size={13} />{disabled ? '查看原文' : '编辑来源'}</summary>
            {area}
          </details>
        </>
      ) : area}
    </Field>
  );
}

export default function EntryEditor({ id, rows, onChanged, tick }) {
  const { api } = useApp();
  const { pid, scope } = useProject();
  const inheritanceNoteId = useId();
  const lockFor = useLockCopy();
  const [entry, setEntry] = useState(null);
  const wholeEntryReadonly = inheritanceEditing(entry).wholeEntryReadonly;
  const [error, setError] = useState(null);
  const [form, setForm] = useState(null);
  const [hasDraft, setHasDraft] = useState(false);
  const [staleDraft, setStaleDraft] = useState(false);
  const [externalUpdate, setExternalUpdate] = useState(false);
  const [loadedDraftAt, setLoadedDraftAt] = useState(null);
  const [save, setSave] = useState({ kind: 'idle', at: null });
  const [result, setResult] = useState(null);
  const [loadedVersion, setLoadedVersion] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [discardOpen, setDiscardOpen] = useState(false);
  const [raw, setRaw] = useState(false);
  const [dsDraft, setDsDraft] = useState(null);
  const [anchorLabels, setAnchorLabels] = useState({});
  const draftUpdate = useDraftUpdate();
  const [rawDraftConflict, setRawDraftConflict] = useState(false);
  const dirty = useRef(false);
  const localEdits = useRef(false);
  const formRef = useRef(null);
  formRef.current = form;
  const saveQueue = useRef(Promise.resolve());
  const baseRef = useRef('');
  const hasDraftRef = useRef(false);
  const [, setNow] = useState(0);

  const load = useCallback(async ({ keepResult, preserveEdits = false } = {}) => {
    try {
      await saveQueue.current; // 排着的暂存先落地，再读
      const e = await api.studioEntry(pid, id);
      const prevRevision = baseRef.current;
      const sync = preserveEdits
        ? planExternalSync({ baseRevision: prevRevision, remoteRevision: e.revision, hasLocalEdits: localEdits.current || dirty.current })
        : null;
      if (sync?.action === 'warn') {
        setEntry((previous) => ({ ...previous, write_pause: e.write_pause, base_protection: e.base_protection }));
        setStaleDraft(true);
        setExternalUpdate(true);
        return;
      }
      if (sync?.action === 'none') {
        setEntry((previous) => (previous ? { ...previous, write_pause: e.write_pause, base_protection: e.base_protection } : e));
        return;
      }
      if (preserveEdits && (localEdits.current || dirty.current)) {
        setEntry((previous) => ({ ...previous, write_pause: e.write_pause, base_protection: e.base_protection }));
        return;
      }
      const project = await api.project(pid);
      setLoadedVersion(project.version_label || '');
      draftUpdate.accept(e.draft);
      setEntry(e);
      setError(null);
      const { active: d, stale } = openDraft(e.draft);
      setForm(formFromEntry(e, d?.form));
      setHasDraft(!!d);
      hasDraftRef.current = !!d;
      setStaleDraft(!!stale);
      setExternalUpdate(false);
      baseRef.current = d?.base_revision || e.revision;
      setLoadedDraftAt(d ? d.updated_at : null);
      setSave({ kind: 'idle', at: d?.updated_at || null });
      setDsDraft(null);
      dirty.current = false;
      localEdits.current = !!d;
      if (!keepResult) setResult(null);
    } catch (e) {
      setError(e);
    }
  }, [api, pid, id]);

  useEffect(() => { setEntry(null); setForm(null); setRaw(false); setResult(null); setExternalUpdate(false); load(); }, [load]);
  // 「草稿已暂存 · N 分钟前」每半分钟走一次
  useEffect(() => { const t = setInterval(() => setNow((n) => n + 1), 30000); return () => clearInterval(t); }, []);

  // 返回 {ok, saved}：saved 表示这次确实存了一份草稿。排队执行，排到时才读最新的表单
  const putDraft = useCallback(async () => {
    if (wholeEntryReadonly) return { ok: true, saved: false };
    const out = await enqueueLatestDraftSave(saveQueue, dirty, async () => {
      setSave({ kind: 'saving', at: null });
      try {
        const result = await api.saveStudioDraft(pid, id, { base_revision: baseRef.current, form: formRef.current, expected_draft_update_tag: draftUpdate.tag.current });
        draftUpdate.accept(result.draft);
        return result;
      } catch (error) { draftUpdate.reject(error); throw error; }
    }, draftUpdate.blocked);
    if (out.saved) {
      const r = out.result;
      hasDraftRef.current = true;
      setHasDraft(true);
      setStaleDraft(false); // 基于当前版本存了新草稿，旧版本草稿被它替换
      setEntry((e) => (e ? { ...e, draft: r.draft, status: 'editing' } : e));
      setSave({ kind: 'saved', at: r.saved_at });
    } else if (!out.ok) {
      // 失败时改动还留着（表单不动、仍算没存），下次暂存或离开前再试
      const e = out.error;
      if (!e) return out;
      setSave({ kind: 'error', at: null });
      // 表单写不进原文（改 Key、这类条目的数据来源、加不了的关联）：服务端的说法更具体
      const unsupported = Object.values(e.details?.fields || {}).some((c) => c === 'rename_unsupported' || c === 'unsupported');
      toast(unsupported && e.serverMessage ? e.serverMessage : errorText(e), 'alert');
    }
    return out;
  }, [api, pid, id, wholeEntryReadonly]);

  // 自动暂存：停手 2 秒存一次（契约 ST-07 建议节流）
  useEffect(() => {
    if (!dirty.current) return undefined;
    const t = setTimeout(putDraft, AUTOSAVE_MS);
    return () => clearTimeout(t);
  }, [form, putDraft]);
  // 有草稿或没存完的修改时挡住版本回退（develop 的 studio-editor 同口径）
  useEffect(() => {
    setWorkspaceDirty('studio-editor', hasDraft || dirty.current || save.kind === 'saving' || save.kind === 'error');
    return () => setWorkspaceDirty('studio-editor', false);
  }, [hasDraft, save.kind, form]);
  // 换条目、离开页面前把没存的存掉
  const flushRef = useRef(putDraft);
  flushRef.current = putDraft;
  useEffect(() => () => { flushRef.current(); }, [id]);

  // 草稿里新填的证据锚点：经 EV-29 解析出业务说法
  const unknownAnchors = (form?.fields || []).map((f) => f.evidence_anchor)
    .filter((a) => a && !anchorLabels[a] && !(entry?.fields || []).some((f) => f.evidence?.anchor === a));
  // 章节里的出处芯片：资料已删除的置灰（develop knownPaths）
  const known = useKnownMaterials();
  const unknownKey = unknownAnchors.join('|');
  useEffect(() => {
    if (!unknownKey) return;
    api.resolveAnchors(pid, unknownKey.split('|'))
      .then((r) => setAnchorLabels((m) => ({ ...m, ...Object.fromEntries((r.items || []).map((x) => [x.anchor, resolutionLabel(x) || ''])) })))
      .catch(() => {});
  }, [api, pid, unknownKey]);

  const change = (patch) => {
    if (wholeEntryReadonly) return;
    dirty.current = true;
    localEdits.current = true;
    setForm((f) => ({ ...f, ...patch }));
  };
  const setField = (i, patch) => change({ fields: form.fields.map((f, j) => (j === i ? { ...f, ...patch } : f)) });

  const ref = entry ? { kind: entry.kind, id: entry.id, key: entry.key, name: entry.name } : null;
  const lockInfo = entry ? lockFor(ref, entry.name) : null;
  const errs = useMemo(() => (result?.kind === 'fail' ? fieldErrorMap(result.raw) : {}), [result]);
  const changes = useMemo(() => (entry && form ? summarizeFormChanges(entry, form) : []), [entry, form]);

  const submit = async () => {
    if (wholeEntryReadonly) return;
    if (localEdits.current) dirty.current = true;
    const flushed = await putDraft();
    if (!flushed.ok) return;
    if (!hasDraftRef.current && !flushed.saved) { toast('没有改动', 'info'); return; }
    const before = entry;
    const submitted = formRef.current;
    setSubmitting(true);
    try {
      const r = await api.submitStudioEntry(pid, id, { expected_draft_update_tag: draftUpdate.tag.current });
      if (r.result === 'committed') {
        localEdits.current = false;
        const label = (anchor) => r.entry?.fields?.find((f) => f.evidence?.anchor === anchor)?.evidence?.label;
        setResult({ kind: 'pass', version: r.version_label, summary: commitSummary(summarizeFormChanges(before, submitted), submitted, label) });
        toast(`检查通过，已保存为新版本 ${r.version_label}`, 'check');
        await load({ keepResult: true });
      } else if (r.result === 'rejected') {
        setResult({ kind: 'fail', summary: rejectSummary(r), raw: r });
      } else {
        setResult({ kind: 'review', points: r.review_points || [], cid: r.conversation_id });
        await load({ keepResult: true });
      }
      onChanged?.();
    } catch (e) {
      draftUpdate.reject(e);
      toast(errorText(e), e.isLocked ? 'lock' : 'alert');
    } finally {
      setSubmitting(false);
    }
  };

  const discard = async () => {
    setDiscardOpen(false);
    try {
      if (draftUpdate.blocked.current || externalUpdate) {
        // 冲突窗口只能放弃自己的输入，不能删除其他窗口的草稿。
        await load();
        return;
      }
      dirty.current = false;
      localEdits.current = false;
      await saveQueue.current; // 等正在存的那次落地，免得放弃之后又被它存回来
      if (hasDraftRef.current || staleDraft) await api.discardStudioDraft(pid, id, { expected_draft_update_tag: draftUpdate.tag.current });
      toast('已放弃草稿', 'undo');
      await load();
      onChanged?.();
    } catch (e) {
      dirty.current = true;
      localEdits.current = true;
      draftUpdate.reject(e);
      toast(errorText(e), 'alert');
    }
  };

  // 别处改了这个条目（助手、MCP、另一会话）：保留当前表单并提醒，由用户明确重新加载
  const mountTick = useRef(tick);
  useEffect(() => {
    if (tick === mountTick.current) return;
    mountTick.current = tick;
    if (!raw) load({ preserveEdits: true });
  }, [tick]); // eslint-disable-line react-hooks/exhaustive-deps

  if (error) {
    return <div className="stt-r card"><div className="sd-empty">{errorText(error)}</div></div>;
  }
  if (!entry || !form) {
    return <div className="stt-r card"><div className="sd-empty">正在读取…</div></div>;
  }

  const isObject = entry.kind === 'object';
  const baseProtection = entry.base_protection;
  const updatePaused = !!entry.write_pause;
  const baseReadonly = wholeEntryReadonly || !!baseProtection?.readonly;
  const editState = inheritanceEditing(entry);
  const fieldsByCol = new Map((entry.fields || []).map((f) => [f.column, f.evidence]));
  // 派生、非库字段标签跟着已保存的属性规则走（按列名对上）；有标签时属性列放宽，放得下名字和标签
  const tags = isObject ? fieldTags(entry) : {};
  const tagged = form.fields.some((f) => tags[f.column]);
  const exclude = [...(isObject ? [] : [entry.id]), ...(form.relations || [])];
  const relRows = (form.relations || []).map((rid) => rows.find((r) => r.id === rid) || { id: rid, name: rid.split(':').pop() });
  const saveText = draftUpdate.conflict ? '修改未暂存' : save.kind === 'saving' ? '正在暂存…'
    : save.kind === 'error' ? '暂存失败，稍后再试'
      : hasDraft ? `草稿已暂存 · ${relativeTime(save.at || entry.draft?.updated_at) || '刚刚'}` : '';

  return (
    <div className="stt-r card" data-draft-conflict-editor>
      <div className="card-h stt-editor-head">
        <div className="stt-editor-title">
          <KindDot kind={entry.kind} />
          <h3 title={entry.name}>{entry.name}</h3>
          <KindChip kind={entry.kind} />
        </div>
        <span className="mono xs muted stt-editor-key" title={entry.key}>{entry.key}</span>
        <div className="stt-editor-actions">
          <Button size="sm" icon="sparkle" disabled={updatePaused} onClick={() => askAssistant(pid, entry.id)}>问助手</Button>
          <Button size="sm" kind="ghost" icon={raw ? 'arrowl' : 'code'} onClick={async () => { if (raw && rawDraftConflict) { toast('请先处理原文中的草稿冲突', 'alert'); return; } if (!raw && !(await putDraft()).ok) return; setRaw((v) => !v); if (raw) load(); }}>
            {raw ? '返回结构化编辑' : editState.rawReadonly ? '查看原文' : '编辑原文（高级）'}
          </Button>
        </div>
      </div>
      {raw ? (
        <Suspense fallback={<div className="stt-raw"><div className="sd-empty">正在打开原文…</div></div>}>
          <RawEditor
            entry={entry}
            onDraftConflict={setRawDraftConflict}
            lockInfo={lockInfo}
            lock={scope}
            tick={tick}
            onBack={() => { setRaw(false); load(); }}
            onSaved={() => onChanged?.()}
          />
        </Suspense>
      ) : (
        <>
          <div className="stt-bar">
            <span className="row g4"><Icon name="history" size={12} />{loadedDraftAt ? `已载入上次未保存的草稿（${hhmm(loadedDraftAt)}）` : `当前版本 ${loadedVersion}`}</span>
            {saveText ? (
              <>
                <span>·</span>
                <span className="row g4">{save.kind === 'error' ? <Icon name="alert" size={12} /> : save.kind === 'saving' ? <span className="spin" /> : <Icon name="check" size={12} />}{saveText}</span>
              </>
            ) : null}
          </div>
          {lockInfo || result ? (
            <div style={{ padding: '12px 18px 0' }}>
              {lockInfo ? <LockBar info={lockInfo} lock={scope} /> : <ResultNote result={result} pid={pid} />}
            </div>
          ) : null}
          <div className={cx('bd', lockInfo && 'stt-lock')}>
            {draftUpdate.conflict ? <DraftConflictNote onReload={() => load()} /> : null}
            {baseProtection || updatePaused ? <Note tone="gray" icon="lock" className="mb12"><span id={inheritanceNoteId}>{editState.notice}</span></Note> : null}
            <InheritanceRecovery entry={entry} />
            {externalUpdate ? (
              <div className="note amber mb12">
                <Icon name="alert" />
                <div className="grow">其他窗口或会话已保存新版本，当前内容未更新，请重新加载</div>
                <Button size="xs" kind="primary" onClick={() => setDiscardOpen(true)}>放弃并加载最新</Button>
              </div>
            ) : staleDraft ? <Note tone="amber" icon="history" className="mb12">{STALE_DRAFT_TEXT}</Note> : null}
            {hasDraft && entry.draft && !entry.draft.form ? <Note tone="gray" icon="code" className="mb12">{editState.rawReadonly ? '这份草稿在原文里，可通过「查看原文」查看，或放弃草稿。' : '这份草稿在原文里，去「编辑原文（高级）」继续'}</Note> : null}
            <div className="grid2">
              <Field label="名称" req><Inp disabled={updatePaused || baseReadonly} value={form.name} onChange={(e) => change({ name: e.target.value })} /></Field>
              <Field label="Key"><Inp disabled={wholeEntryReadonly || !!baseProtection} mono value={form.key} onChange={(e) => change({ key: e.target.value })} /></Field>
            </div>
            <div className="mt12">
              <Field label="描述"><Area disabled={updatePaused || baseReadonly} minHeight={58} textareaStyle={{ height: 40 }} value={form.description} onChange={(e) => change({ description: e.target.value })} /></Field>
              {baseProtection ? <RestoreInherited api={api} pid={pid} entry={entry} member={isObject ? 'body' : 'file'}
                disabled={updatePaused || !!lockInfo || hasDraft || staleDraft || !!changes.length || submitting}
                onRestored={async () => { await load(); onChanged?.(); }} /> : null}
            </div>
            {isObject ? (
              <>
                <div className="sec-t mt16">属性 · {form.fields.length}<span className="sp" /><Button size="xs" kind="ghost" icon="plus" disabled={wholeEntryReadonly} onClick={() => change({ fields: [...form.fields, { name: '', column: '', type: '文本', evidence_anchor: null, expert_confirmed: false }] })}>添加属性</Button></div>
                <div className="tbl-wrap">
                  <table className="tbl stt-ed" style={{ tableLayout: 'fixed' }}>
                    <colgroup><col style={{ width: tagged ? 172 : 112 }} /><col style={{ width: 150 }} /><col style={{ width: 92 }} /><col /></colgroup>
                    <thead><tr><th>属性</th><th>列名</th><th>类型</th><th>证据</th></tr></thead>
                    <tbody>
                      {form.fields.map((f, i) => {
                        const inherited = baseProtection?.attributes?.includes(f.column);
                        const readonly = wholeEntryReadonly || baseReadonly && inherited;
                        const colErr = errs[`fields[${i}].column`];
                        const evErr = errs[`fields[${i}].evidence`];
                        return (
                          <tr key={i}>
                            <td>
                              {tags[f.column] ? (
                                <div className="row g4">
                                  <input disabled={readonly} className="cell" style={{ minWidth: 0 }} value={f.name} placeholder="属性" onChange={(e) => setField(i, { name: e.target.value })} />
                                  <Chip tone={tags[f.column] === '派生' ? 'indigo' : 'gray'} sm>{tags[f.column]}</Chip>
                                </div>
                              ) : <input disabled={readonly} className="cell" value={f.name} placeholder="属性" onChange={(e) => setField(i, { name: e.target.value })} />}
                            </td>
                            <td>
                              <input disabled={wholeEntryReadonly || inherited} className={cx('cell mono', colErr && 'err')} value={f.column} placeholder="列名" onChange={(e) => setField(i, { column: e.target.value })} />
                              {colErr ? <div className="xs" style={{ color: 'var(--red)', marginTop: 3 }}>{colErr}</div> : null}
                            </td>
                            <td><input disabled={readonly} className="cell" value={f.type} onChange={(e) => setField(i, { type: e.target.value })} />
                              {baseProtection && !inherited ? <label className="xs muted">属性规则
                                <input name={`field-rules-${i}`} className="cell" disabled={wholeEntryReadonly} value={f.rules ?? ''}
                                  onChange={(e) => setField(i, { rules: e.target.value })} />
                              </label> : null}
                            </td>
                            <td style={{ position: 'relative' }}>
                              {readonly ? <span className="xs muted">{f.evidence_anchor || '继承资料依据'}</span> : <EvidenceInput
                                field={f} cell={fieldsByCol.get(f.column)} label={anchorLabels[f.evidence_anchor]} err={evErr}
                                onChange={(p) => setField(i, p)}
                                onPick={(anchor, label) => { setAnchorLabels((m) => ({ ...m, [anchor]: label })); setField(i, { evidence_anchor: anchor }); }}
                              />}
                              {inherited ? <RestoreInherited api={api} pid={pid} entry={entry}
                                member={baseProtection.restore_members.find((item) => { try { const [kind, key] = JSON.parse(item.id); return kind === 'attributes' && key === f.column; } catch { return false; } })?.id}
                                disabled={updatePaused || !!lockInfo || hasDraft || staleDraft || !!changes.length || submitting}
                                onRestored={async () => { await load(); onChanged?.(); }} /> : null}
                              {!inherited ? <button type="button" className="rm" title="删除这个属性" disabled={wholeEntryReadonly} style={{ position: 'absolute', right: 2, top: 10 }} onClick={() => change({ fields: form.fields.filter((_, j) => j !== i) })}><Icon name="x" size={12} /></button> : null}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </>
            ) : (
              Object.entries(form.sections || {}).map(([title, text]) => (
                <div className="mt12" key={title}>
                  <SectionField
                    title={title}
                    text={text}
                    disabled={updatePaused || baseReadonly}
                    origin={entry.path.split('/').pop()}
                    known={known}
                    entry={entry.path}
                    onChange={(event) => change({ sections: { ...form.sections, [title]: event.target.value } })}
                  />
                </div>
              ))
            )}
            <div className="sec-t mt16">{isObject ? '关联对象' : '关联条目'}</div>
            <div className="row wrap" style={{ gap: 6 }}>
              {relRows.map((r) => (
                <span key={r.id} className="chip line">
                  <Icon name="link" />{r.name}
                  {!inheritedRelation(entry, r) ? <button type="button" className="faint" aria-label={`移除关联 ${r.name}`} style={{ marginLeft: 4, cursor: 'pointer' }} onClick={() => change({ relations: form.relations.filter((x) => x !== r.id) })}>×</button> : null}
                </span>
              ))}
              <RelationPicker rows={rows.filter((r) => (isObject ? r.kind === 'object' : true))} exclude={exclude}
                disabled={editState.wholeEntryReadonly} describedBy={baseProtection || updatePaused ? inheritanceNoteId : undefined}
                onPick={(r) => change({ relations: [...(form.relations || []), r.id] })} />
            </div>
            {(baseProtection?.restore_members || []).filter((item) => item.id.startsWith('["relations"')).map((item) => (
              <div key={item.id} className="row g8 mt8"><span className="xs muted">{item.label}</span>
                <RestoreInherited api={api} pid={pid} entry={entry} member={item.id}
                  disabled={updatePaused || !!lockInfo || hasDraft || staleDraft || !!changes.length || submitting}
                  onRestored={async () => { await load(); onChanged?.(); }} /></div>
            ))}
            {isObject ? (
              <div className="mt16">
                <Field label="数据来源">
                  <Inp
                    icon="db"
                    placeholder="不落库填「无」"
                    value={dsDraft ?? dsText(form, entry)}
                    disabled={updatePaused || baseReadonly}
                    onChange={(e) => setDsDraft(e.target.value)}
                    onBlur={() => { if (dsDraft != null) { change({ data_source: parseDs(dsDraft) }); setDsDraft(null); } }}
                  />
                </Field>
              </div>
            ) : null}
          </div>
          <div className="stt-ft">
            <span className="sp" />
            <Button kind="ghost" disabled={updatePaused || !hasDraft && !staleDraft && !changes.length} onClick={() => setDiscardOpen(true)}>放弃草稿</Button>
            <Button kind="primary" icon="check" disabled={!!lockInfo || submitting || editState.wholeEntryReadonly} onClick={submit}>{submitting ? '检查中…' : '保存'}</Button>
          </div>
        </>
      )}
      <Modal
        open={discardOpen}
        className="studio-draft-discard-dialog"
        onClose={() => setDiscardOpen(false)}
        icon="trash"
        danger
        title="放弃草稿？"
        w={440}
        foot={<><Button onClick={() => setDiscardOpen(false)}>继续编辑</Button><Button kind="danger" onClick={discard}>放弃</Button></>}
      >
        <div className="sm muted">{changes.length ? `本次草稿改了 ${changes.length} 处：${changes.join('、')}。` : staleDraft ? '放弃基于旧版本的那份草稿。' : '草稿和当前版本一样，没有改动。'}</div>
      </Modal>
    </div>
  );
}

