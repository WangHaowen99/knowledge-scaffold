// 启用、更新的流程与弹窗（插件中心、插件详情共用）：
// 启用：PL-03 兼容检查 → 启用弹窗（检查、会带来什么、界面、生效时机）→ PL-06；
// 更新：PL-03 → 不通过弹「暂时不能更新」；纯数据包弹「更新 x → y」；其余直接 PL-07。
import { useEffect, useRef, useState } from 'react';
import { useApp } from '../../app/context.js';
import { toast } from '../../app/toast.jsx';
import { errorText } from '../../api/errors.js';
import {
  Button, Chip, Icon, Modal, Note,
} from '../../ui/index.jsx';
import { PackIcon, UiChip } from './catalogCards.jsx';
import {
  PACK_CATEGORIES, blockedView, bringsView, compatView, dependencyInstruction, effectiveNote, enableToast, impactText, isDataPack, uiEffectText, updateRoute, updateToast,
} from './catalogModel.js';

function Brings({ brings }) {
  const v = bringsView(brings);
  if (v.list) {
    return <ul className="sm" style={{ paddingLeft: 18, color: 'var(--ink2)', lineHeight: 1.8 }}>{v.list.map((x) => <li key={x}>{x}</li>)}</ul>;
  }
  return <div className="sm muted">{v.text}</div>;
}

// 兼容检查（R13）：全部通过时一行，点开看明细；有不通过的默认展开、只列不通过的
function CompatChecks({ compat, ui }) {
  const v = compatView(compat.checks, ui);
  const [open, setOpen] = useState(v.expanded);
  const shown = open || v.expanded;
  return (
    <div>
      <div className="row sm" style={v.ok ? { cursor: 'pointer' } : undefined} onClick={v.ok ? () => setOpen((x) => !x) : undefined}>
        <Chip tone={v.ok ? 'teal' : 'red'} sm icon={v.ok ? 'check' : 'x'}>{v.summary}</Chip>
        {v.ok ? <span className="faint"><Icon name={open ? 'chevu' : 'chevd'} size={12} /></span> : null}
      </div>
      {shown ? (
        <div className="col mt8" style={{ gap: 6 }}>
          {v.rows.map((c) => (
            <div className="row sm" key={c.id}>
              <span style={{ color: c.ok ? 'var(--teal)' : 'var(--red)', display: 'inline-flex' }}><Icon name={c.ok ? 'check' : 'x'} size={12} /></span>
              <span>{c.label}</span><span className="sp" /><span className="muted xs">{c.detail}</span>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

function EnableDialog({ dlg, projectName, busy, onOk, onClose }) {
  const { pack: p, compat, error } = dlg;
  const blocked = compat && !compat.ok ? blockedView(compat) : null;
  const instruction = dependencyInstruction(p, compat);
  return (
    <Modal
      open
      onClose={onClose}
      icon="puzzle"
      title={`启用到「${projectName}」`}
      w={560}
      foot={(
        <>
          <Button onClick={onClose}>取消</Button>
          <Button kind="primary" icon="check" disabled={!compat?.ok || busy || !dlg.projectId} onClick={onOk}>启用</Button>
        </>
      )}
    >
      <div className="row g12 mb12">
        <PackIcon category={p.category} />
        <div><div className="b">{p.label}</div><div className="mono xs muted">{p.name}@{p.latest || p.version}</div></div>
      </div>
      {!compat && !error ? <div className="row sm muted"><span className="spin" />正在检查…</div> : null}
      {error ? <Note tone="red">兼容检查没做成：{error}</Note> : null}
      {compat ? <CompatChecks key={compat.ok ? 'ok' : 'no'} compat={compat} ui={p.ui} /> : null}
      {blocked ? <Note tone="red" className="mt12">暂时不能启用：{blocked.reason}</Note> : null}
      {instruction ? <Note tone="gray" className="mt12">{instruction}</Note> : null}
      <div className="sec-t" style={{ marginTop: 16 }}>会带来什么</div>
      {compat ? <Brings brings={compat.brings} /> : <div className="sm muted">{p.description}</div>}
      <div className="sec-t" style={{ marginTop: 16 }}>界面</div>
      <div className="row g8 sm"><UiChip ui={p.ui} fallback /><span className="muted">{uiEffectText(compat?.ui_effect, p.ui)}</span></div>
      <div className="mt12">
        <Note tone="gray" icon="clock">{effectiveNote(compat?.effective || (isDataPack(p) ? 'immediate' : 'next_message'))}</Note>
      </div>
    </Modal>
  );
}

function ConfirmUpdateDialog({ dlg, busy, onOk, onClose }) {
  const { pack: p, compat, to } = dlg;
  const from = p.locked_version || p.version;
  return (
    <Modal
      open
      onClose={onClose}
      icon="refresh"
      title={`更新 ${p.name} ${from} → ${to}`}
      sub={`项目「${dlg.projectName}」 · ${PACK_CATEGORIES[p.category]?.[0] || ''} · ${compat.effective === 'immediate' ? '现读即生效' : '下一条消息生效'}`}
      w={560}
      foot={(
        <>
          <Button onClick={onClose}>取消</Button>
          <Button kind="primary" icon="refresh" disabled={busy} onClick={onOk}>更新</Button>
        </>
      )}
    >
      <div className="sec-t">这个版本带来</div>
      <Brings brings={compat.brings} />
      <div className="sec-t" style={{ marginTop: 12 }}>对已有产物的影响</div>
      <Note tone="teal" icon="shieldok">{impactText(compat.impact)}</Note>
    </Modal>
  );
}

function BlockedDialog({ dlg, onClose }) {
  const { pack: p, compat, to } = dlg;
  const v = blockedView(compat);
  return (
    <Modal
      open
      onClose={onClose}
      icon="alert"
      danger
      title={`暂时不能更新到 ${to}`}
      sub={`本项目继续用 ${p.locked_version || p.version}`}
      w={520}
      foot={<Button kind="primary" onClick={onClose}>知道了</Button>}
    >
      <Note tone="red">{v.reason}</Note>
      {v.details.map((t) => <div className="sm muted mt12" key={t}>{t}</div>)}
    </Modal>
  );
}

/**
 * 启用、更新。onChanged 在切换成功后调（页面重取 PL-01 / PL-02）。
 * 返回 { act(action, pack, opts), busy, dialogs }；action 为 enable | update。
 */
export function usePackActions({ projectId, projectName, onChanged }) {
  const { api } = useApp();
  const [dlg, setDlg] = useState(null);
  const [busy, setBusy] = useState(null);
  const projectRef = useRef(projectId);
  const requestRef = useRef(0);
  const busyRef = useRef(0);
  projectRef.current = projectId;
  const close = () => { requestRef.current += 1; setDlg(null); };
  useEffect(() => { close(); busyRef.current += 1; setBusy(null); }, [projectId]);
  const startBusy = (packName) => { const token = ++busyRef.current; setBusy(packName); return token; };
  const endBusy = (token) => { if (busyRef.current === token) setBusy(null); };

  const compatOf = (p, version, target) => api.packCompatibility(p.name, version, { project_id: target });
  const failed = (e, p, to, target, request) => {
    if (e?.code === 'pack_incompatible' && e.details?.checks) {
      if (projectRef.current === target && requestRef.current === request) setDlg({ kind: 'blocked', pack: p, projectId: target, to, compat: { ok: false, checks: e.details.checks, blocked_reason: null } });
    } else if (projectRef.current === target && requestRef.current === request) toast(errorText(e), 'alert');
  };

  async function enable(p) {
    if (!projectId) { toast('先选一个项目', 'info'); return; }
    const target = projectId;
    const request = ++requestRef.current;
    setDlg({ kind: 'enable', pack: p, projectId: target, projectName, compat: null, error: null });
    try {
      const compat = await compatOf(p, p.latest || p.version, target);
      setDlg((d) => (d?.kind === 'enable' && d.pack.name === p.name && d.projectId === target && projectRef.current === target && requestRef.current === request ? { ...d, compat } : d));
    } catch (e) {
      setDlg((d) => (d?.kind === 'enable' && d.pack.name === p.name && d.projectId === target && projectRef.current === target && requestRef.current === request ? { ...d, error: errorText(e) } : d));
    }
  }
  async function confirmEnable() {
    if (!dlg?.projectId || dlg.projectId !== projectRef.current || !dlg.compat?.ok) return;
    const p = dlg.pack;
    const target = dlg.projectId;
    const targetName = dlg.projectName;
    const request = ++requestRef.current;
    const busyToken = startBusy(p.name);
    try {
      const res = await api.enablePack(target, { name: p.name, version: p.latest || p.version });
      toast(enableToast(p, res, targetName), 'check');
      if (projectRef.current === target && requestRef.current === request) close();
      onChanged?.({ projectId: target, projectName: targetName, packLabel: p.label });
    } catch (e) {
      if (e?.code === 'pack_incompatible' && e.details?.checks) setDlg((d) => (d?.kind === 'enable' && d.projectId === target && projectRef.current === target && requestRef.current === request ? { ...d, compat: { ...(d.compat || {}), ok: false, checks: e.details.checks } } : d));
      else if (projectRef.current === target && requestRef.current === request) toast(errorText(e), 'alert');
    } finally { endBusy(busyToken); }
  }

  async function upgrade(p, to, target, targetName, { viaDialog = false, effective } = {}) {
    if (!target || projectRef.current !== target) return;
    const request = ++requestRef.current;
    const busyToken = startBusy(p.name);
    try {
      const res = await api.upgradePack(target, p.name, effective ? { to_version: to, effective } : { to_version: to });
      toast(`项目「${targetName}」：${effective === 'next_autobuild' ? `已排好，下次自主构建时启用${p.label} ${to}` : updateToast(p, to, res, viaDialog)}`, 'refresh');
      if (projectRef.current === target && requestRef.current === request) close();
      onChanged?.(null, target);
    } catch (e) { failed(e, p, to, target, request); } finally { endBusy(busyToken); }
  }

  async function update(p, { effective } = {}) {
    if (!projectId) { toast('先选一个项目', 'info'); return; }
    const target = projectId;
    const targetName = projectName;
    const to = p.latest;
    const request = ++requestRef.current;
    const busyToken = startBusy(p.name);
    let compat;
    try {
      compat = await compatOf(p, to, target);
    } catch (e) {
      if (projectRef.current === target && requestRef.current === request) toast(errorText(e), 'alert');
      endBusy(busyToken);
      return;
    }
    endBusy(busyToken);
    if (projectRef.current !== target || requestRef.current !== request) return;
    const route = updateRoute(p, compat);
    if (route === 'blocked') setDlg({ kind: 'blocked', pack: p, projectId: target, projectName: targetName, compat, to });
    else if (route === 'confirm' && !effective) setDlg({ kind: 'confirm', pack: p, projectId: target, projectName: targetName, compat, to });
    else await upgrade(p, to, target, targetName, { effective });
  }

  const act = (action, p, opts) => {
    if (action === 'enable') return enable(p);
    if (action === 'update') return update(p, opts);
    return null;
  };

  let dialogs = null;
  if (dlg?.kind === 'enable' && dlg.projectId === projectId) dialogs = <EnableDialog dlg={dlg} projectName={dlg.projectName} busy={!!busy} onOk={confirmEnable} onClose={close} />;
  else if (dlg?.kind === 'confirm' && dlg.projectId === projectId) dialogs = <ConfirmUpdateDialog dlg={dlg} busy={!!busy} onOk={() => upgrade(dlg.pack, dlg.to, dlg.projectId, dlg.projectName, { viaDialog: true })} onClose={close} />;
  else if (dlg?.kind === 'blocked' && dlg.projectId === projectId) dialogs = <BlockedDialog dlg={dlg} onClose={close} />;
  return { act, busy, dialogs };
}
