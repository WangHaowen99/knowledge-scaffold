// 设置 (ontology-package/v1 §8, §9): who can do what, the version new sessions
// use, the evaluation question set and "评测 before publishing", deleting the package.

import { useRef, useState } from 'react';
import type { Access, Member, PackageSettings, Role } from '../api/types.ts';
import { parseEvalSet } from '../logic/evalSet.ts';
import { firstChar } from '../logic/format.ts';
import { packageHash } from '../logic/route.ts';
import { A, Tap, TBtn, toast } from '../ui/common.tsx';
import { Icon } from '../ui/Icon.tsx';
import { invalidate, useApi, useLoad } from '../ui/load.ts';
import type { PkgCtx } from './PackagePage.tsx';

const ROLE_LABEL: Record<Role, string> = { owner: '可管理', builder: '可构建', asker: '可提问' };
const ROLES: Role[] = ['owner', 'builder', 'asker'];

export function SettingsTab({ ctx }: { ctx: PkgCtx }) {
  const api = useApi();
  const access = useLoad(`p:${ctx.pid}:access`, () => api.access(ctx.pid));
  const settings = useLoad(`p:${ctx.pid}:settings`, () => api.settings(ctx.pid));
  const me = useLoad('whoami', () => api.whoami());
  const canManage = ctx.pkg.access?.role === 'owner' || ctx.pkg.access == null;

  const saveAccess = async (next: Access) => {
    try {
      access.set(await api.putAccess(ctx.pid, next));
    } catch (e) {
      toast((e as Error).message, true);
      access.reload();
    }
  };
  const saveSettings = async (next: PackageSettings, done?: string) => {
    try {
      settings.set(await api.putSettings(ctx.pid, next));
      invalidate('pkgs');
      invalidate(`p:${ctx.pid}:versions`);
      if (done) toast(done);
    } catch (e) {
      toast((e as Error).message, true);
      settings.reload();
    }
  };

  return (
    <div className="setg">
      <AccessCard access={access.data} me={me.data?.user ?? null} canManage={canManage} save={saveAccess} />
      <VersionCard ctx={ctx} settings={settings.data} canManage={canManage} save={saveSettings} />
      <DangerCard ctx={ctx} canManage={canManage} />
    </div>
  );
}

function AccessCard({ access, me, canManage, save }: { access?: Access; me: string | null; canManage: boolean; save: (a: Access) => void }) {
  const [menu, setMenu] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [draft, setDraft] = useState<{ type: Member['type']; id: string; role: Role }>({ type: 'group', id: '', role: 'asker' });
  const members = access?.members ?? [];
  const setRole = (m: Member, role: Role | null) => {
    if (!access) return;
    setMenu(null);
    const rest = members.filter((x) => !(x.type === m.type && x.id === m.id));
    save({ ...access, members: role ? members.map((x) => (x === m ? { ...x, role } : x)) : rest });
  };
  const add = () => {
    if (!access || !draft.id.trim()) return;
    const id = draft.id.trim();
    save({ ...access, members: [...members.filter((x) => !(x.type === draft.type && x.id === id)), { type: draft.type, id, name: id, role: draft.role }] });
    setAdding(false);
    setDraft({ type: 'group', id: '', role: 'asker' });
  };
  return (
    <div className="ocard" data-k="acl">
      <div className="oh">访问权限<span className="sp" />{canManage && <TBtn icon="plus" onClick={() => setAdding(!adding)}>添加</TBtn>}</div>
      {adding && (
        <div className="addm">
          <select value={draft.type} onChange={(e) => setDraft({ ...draft, type: e.target.value as Member['type'] })}>
            <option value="group">用户组</option><option value="user">用户</option>
          </select>
          <input autoFocus placeholder="用户或用户组的 ID" value={draft.id} onChange={(e) => setDraft({ ...draft, id: e.target.value })} onKeyDown={(e) => e.key === 'Enter' && add()} />
          <select value={draft.role} onChange={(e) => setDraft({ ...draft, role: e.target.value as Role })}>
            {ROLES.map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}
          </select>
          <Tap className="btn sm pri" onClick={add}>添加</Tap>
        </div>
      )}
      <div style={{ marginTop: 6 }}>
        {members.map((m) => {
          const self = m.type === 'user' && m.id === me;
          const sub = m.type === 'group' ? `用户组${m.size != null ? ` · ${m.size} 人` : ''}` : m.role === 'owner' ? '所有者' : '用户';
          const key = `${m.type}:${m.id}`;
          const editable = canManage && !(self && m.role === 'owner');
          return (
            <div className="mem" key={key}>
              <span className="av2">{self ? '我' : firstChar(m.name)}</span>
              <div><div>{self ? '我' : m.name}</div><div style={{ fontSize: 12, color: '#71717a' }}>{sub}</div></div>
              <span className="rel" style={{ marginLeft: 'auto' }}>
                <Tap className={`role${editable ? '' : ' ro'}`} onClick={() => editable && setMenu(menu === key ? null : key)}>{ROLE_LABEL[m.role]}<Icon name="down" /></Tap>
                {menu === key && (
                  <div className="pop2" style={{ right: 0, top: 26 }}>
                    {ROLES.map((r) => <div key={r} className={`op${r === m.role ? ' on' : ''}`} role="button" tabIndex={0} onClick={() => setRole(m, r)}>{ROLE_LABEL[r]}</div>)}
                    <div className="op bad" role="button" tabIndex={0} onClick={() => setRole(m, null)}>移除</div>
                  </div>
                )}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function VersionCard({ ctx, settings, canManage, save }: { ctx: PkgCtx; settings?: PackageSettings; canManage: boolean; save: (s: PackageSettings, done?: string) => void }) {
  const [open, setOpen] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const current = settings?.default_version ?? ctx.versions.find((v) => v.is_current)?.version ?? ctx.pkg.current_version;
  const importSet = async (f: File | undefined) => {
    if (!f || !settings) return;
    const parsed = parseEvalSet(await f.text());
    if (!parsed.ok) {
      toast(`题集导入失败：${parsed.error}`, true);
      return;
    }
    save({ ...settings, eval: { ...settings.eval, set: { cases: parsed.cases } } }, `已导入评测题集 · ${parsed.cases.length} 题`);
  };
  return (
    <div className="ocard" data-k="verset">
      <div className="oh">当前版本</div>
      <div className="orow" style={{ marginTop: 14 }}>
        新会话默认使用<span style={{ flex: 1 }} />
        <span className="rel">
          <Tap className="ssel" onClick={() => canManage && setOpen(!open)}>v{current}<Icon name="down" /></Tap>
          {open && settings && (
            <div className="pop2" style={{ right: 0, top: 34 }}>
              {ctx.versions.map((v) => (
                <div key={v.version} className={`op${v.version === current ? ' on' : ''}`} role="button" tabIndex={0}
                  onClick={() => { setOpen(false); if (v.version !== current) save({ ...settings, default_version: v.version }, `新会话改用 v${v.version}`); }}>
                  v{v.version}<span className="sc">{v.kind === 'revision' ? '映射修订' : '发布'}</span>
                </div>
              ))}
            </div>
          )}
        </span>
      </div>
      <div className="orow" style={{ marginTop: 14 }}>已锁定旧版本的会话保持不变</div>
      <div className="oh" style={{ marginTop: 22 }}>评测</div>
      <div className="orow" style={{ marginTop: 10 }}>
        评测题集<span style={{ flex: 1 }} />{settings?.eval.set_id ? `${settings.eval.cases ?? 0} 题` : '还没有'}
        {canManage && <A className="imp" k="eval-import" onClick={() => file.current?.click()}>导入</A>}
        <input ref={file} type="file" accept="application/json,.json" style={{ display: 'none' }} onChange={(e) => { void importSet(e.target.files?.[0]); e.target.value = ''; }} />
      </div>
      <div className="orow" style={{ marginTop: 10 }}>
        发布前自动评测<span style={{ flex: 1 }} />
        <Tap className={`tg${settings?.eval.auto_before_publish ? ' on' : ''}`} style={{ transform: 'scale(.8)' }}
          onClick={() => settings && canManage && save({ ...settings, eval: { ...settings.eval, auto_before_publish: !settings.eval.auto_before_publish } })} />
      </div>
    </div>
  );
}

function DangerCard({ ctx, canManage }: { ctx: PkgCtx; canManage: boolean }) {
  const api = useApi();
  const [confirm, setConfirm] = useState(false);
  const remove = async () => {
    if (!confirm) {
      setConfirm(true);
      return;
    }
    try {
      await api.deletePackage(ctx.pid);
      toast(`已删除「${ctx.pkg.name}」`);
      invalidate('pkgs');
      window.location.hash = packageHash({ pid: null });
    } catch (e) {
      const err = e as { code?: string; detail?: { locked_sessions?: number }; message: string };
      const locked = err.detail?.locked_sessions;
      if (err.code === 'conflict') toast(locked ? `有 ${locked} 个会话锁定了版本，先解除锁定` : '有会话锁定了版本，先解除锁定', true);
      else toast(err.message, true);
      setConfirm(false);
    }
  };
  return (
    <div className="ocard danger" style={{ gridColumn: '1 / 3' }} data-k="danger">
      <div className="oh" style={{ color: '#c9373c' }}>删除本体包</div>
      <div className="orow">
        删除后所有版本一起删除；被会话锁定的版本要先解除锁定。<span style={{ flex: 1 }} />
        {canManage && <Tap className="btn sm danger" onClick={remove}>{confirm ? '确认删除' : '删除'}</Tap>}
      </div>
    </div>
  );
}
