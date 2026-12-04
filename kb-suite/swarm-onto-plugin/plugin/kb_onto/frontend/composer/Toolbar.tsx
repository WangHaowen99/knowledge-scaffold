// Under the composer of every agent of the task page: 「知识库」, and 「本体包」 for the modeling and consumer
// agents, with their pickers, and the chosen items as chips above the input. As in the design prototype (task.js
// barHtml, popHtml, chipsHtml).
import { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import type { CSSProperties, ReactNode, RefObject } from 'react';
import { createPortal } from 'react-dom';
import { ask, seg } from '../api';
import { agentOf, isOntologyAgent, picksPackage } from '../agents';
import type { AgentInfo } from '../agents';
import { openPackagePage } from '../hostAdapter';
import { Chevron, Icon, Tile } from '../ui/icons';
import { applyPendingStart, PENDING_EVENT, useSessionContext } from './context';
import type { ContextHandle, KbRef, PackageRef, SessionContext } from './context';
import { knowledgeBaseRefs, toggleKnowledgeRef } from './knowledgeSelection';

type Pop = 'kb' | 'pkg';

export interface ToolbarProps {
  sessionId?: string;
  agentTemplateName?: string;
  ensureSession(): Promise<string | null>;
}

/** The chips outlet; picks before the conversation exists are a draft shown here too. */
export interface ChipsProps {
  sessionId?: string;
  agentTemplateName?: string;
  ensureSession?(): Promise<string | null>;
}

// ---- chips: in their own outlet above the input when Swarm has one, else after the buttons ----------------

let chipOutlets = 0;
const chipListeners = new Set<() => void>();

function chipOutletChanged(delta: number): void {
  chipOutlets += delta;
  for (const listener of chipListeners) listener();
}

function useChipOutletMounted(): boolean {
  return useSyncExternalStore(
    (listener) => {
      chipListeners.add(listener);
      return () => chipListeners.delete(listener);
    },
    () => chipOutlets > 0,
  );
}

export function Chips({ handle }: { handle: ContextHandle }) {
  const { ctx } = handle;
  const chips: Array<{ key: string; kind: 'kb' | 'pkg'; body: ReactNode; remove?: () => void }> = [];
  for (const kb of knowledgeBaseRefs(ctx.kbs)) {
    chips.push({
      key: `kb:${kb.kb_id}`,
      kind: 'kb',
      body: <><Icon name="book" />{kb.name}</>,
      remove: () => void handle.update({ kbs: ctx.kbs.filter((item) => item.kb_id !== kb.kb_id) }),
    });
  }
  if (ctx.package) {
    const pkg = ctx.package;
    chips.push({
      key: `pkg:${pkg.id}`,
      kind: 'pkg',
      body: <><Icon name="cube" />{pkg.mode === 'base' ? <span className="kbo-k">基于</span> : null}{pkg.name}
        {pkg.version ? <span className="kbo-v">v{pkg.version}</span> : null}
        {ctx.locked ? <span className="kbo-lk" title="本会话已锁定此版本"><Icon name="lock" /></span> : null}</>,
      remove: ctx.locked ? undefined : () => void handle.update({ package: null }),
    });
  }
  if (chips.length === 0 && !handle.error) return null;
  return (
    <div className="kbo-chips">
      {chips.map((chip) => (
        <span className={`kbo-cchip kbo-cchip-${chip.kind}`} key={chip.key}>
          {chip.body}
          {chip.remove ? <span className="kbo-x" role="button" aria-label="移除" onClick={chip.remove}><Icon name="x" /></span> : null}
        </span>
      ))}
      {handle.error ? <span className="kbo-chiperr">{handle.error}</span> : null}
    </div>
  );
}

/** The chips outlet (in the composer, above the input). */
export function TaskInputChips(props: ChipsProps) {
  useEffect(() => {
    chipOutletChanged(1);
    return () => chipOutletChanged(-1);
  }, []);
  const agent = agentOf(props.agentTemplateName);
  if (!agent) return null;
  return <ChipsFor agent={agent} {...props} />;
}

function ChipsFor({ agent, sessionId }: ChipsProps & { agent: AgentInfo }) {
  const handle = useSessionContext(sessionId, agent);
  return <div className="kbo-root kbo-chips-outlet"><Chips handle={handle} /></div>;
}

// ---- data for the pickers -----------------------------------------------------------------------------------

interface KbItem {
  id: string;
  name: string;
  stats?: { documents?: number };
}

interface PackageItem {
  id: string;
  name: string;
  status?: 'building' | 'draft' | 'published';
  current_version?: string | null;
  latest_version?: string | null;
  counts?: { objects?: number; operations?: number };
}

interface VersionItem {
  version: string;
  is_current?: boolean;
}


function itemsOf<T>(body: unknown): T[] {
  if (Array.isArray(body)) return body as T[];
  const items = (body as { items?: unknown } | null)?.items;
  return Array.isArray(items) ? (items as T[]) : [];
}

function useLoad<T>(load: () => Promise<T>, deps: unknown[]): { data: T | null; error: string | null } {
  const [state, setState] = useState<{ data: T | null; error: string | null }>({ data: null, error: null });
  useEffect(() => {
    let current = true;
    load()
      .then((data) => current && setState({ data, error: null }))
      .catch((err: unknown) => current && setState({ data: null, error: err instanceof Error ? err.message : String(err) }));
    return () => {
      current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return state;
}

async function loadKbs(): Promise<KbItem[]> {
  return itemsOf<KbItem>(await ask('kb', 'GET', '/v1/kbs'));
}

// ---- popovers ---------------------------------------------------------------------------------------------

const COMPOSER = '[data-testid="chat-panel-compose"], .chat-input-frame, .chat-compose';
// the design opens a picker 144 px below the composer's top edge (clear of a composer without chips by 38 px),
// never over the composer itself, and a little left of its button
const POP_FROM_TOP = 144;
const POP_CLEAR = 2;
const POP_SHIFT: Record<Pop, number> = { kb: -9, pkg: -31.5 };

/** Fixed position under the composer, or over it when the page has no room below. */
function usePlacement(anchor: RefObject<HTMLElement>, pop: RefObject<HTMLElement>, kind: Pop): CSSProperties {
  const [style, setStyle] = useState<CSSProperties>({ visibility: 'hidden' });
  useLayoutEffect(() => {
    if (!anchor.current || !pop.current) return;
    const place = () => {
      if (!anchor.current || !pop.current) return;
      const button = anchor.current.getBoundingClientRect();
      const frame = anchor.current.closest(COMPOSER)?.getBoundingClientRect() ?? button;
      const height = pop.current.offsetHeight;
      const below = Math.max(frame.top + POP_FROM_TOP, frame.bottom + POP_CLEAR);
      const top = below + height <= window.innerHeight - 8 ? below : Math.max(8, frame.top - 8 - height);
      setStyle({ left: Math.max(8, button.left + POP_SHIFT[kind]), top });
    };
    place();
    const observer = new ResizeObserver(place);
    observer.observe(pop.current);
    window.addEventListener('resize', place);
    return () => {
      observer.disconnect();
      window.removeEventListener('resize', place);
    };
  }, [anchor, pop, kind]);
  return style;
}

function Search({ value, onChange, placeholder }: { value: string; onChange(v: string): void; placeholder: string }) {
  return (
    <label className="kbo-ps">
      <Icon name="search" />
      <input value={value} onChange={(event) => onChange(event.target.value)} placeholder={placeholder} autoFocus />
    </label>
  );
}

function KbPop({ handle, close }: { handle: ContextHandle; close(): void }) {
  const [query, setQuery] = useState('');
  const [selection, setSelection] = useState<KbRef[] | null>(null);
  const [saving, setSaving] = useState(false);
  const selected = selection ?? knowledgeBaseRefs(handle.ctx.kbs);
  const { data, error } = useLoad(loadKbs, []);
  const choice = (ref: KbRef) => {
    const checked = selected.some((item) => item.kb_id === ref.kb_id);
    return <input type="checkbox" checked={checked} disabled={saving || (!checked && selected.length >= 50)}
      aria-label={ref.name}
      onChange={() => setSelection((current) => toggleKnowledgeRef(current ?? handle.ctx.kbs, ref))} />;
  };
  const save = async () => {
    setSaving(true);
    await handle.update({ kbs: selected });
    close();
  };
  const q = query.trim().toLowerCase();
  const rows: ReactNode[] = [];
  for (const kb of data || []) {
    if (q && !kb.name.toLowerCase().includes(q)) continue;
    rows.push(
      <label className="kbo-kr" key={kb.id}>
        <Tile id={kb.id} name={kb.name} /><span className="kbo-kname" title={kb.name}>{kb.name}</span>
        <span className="kbo-cnt2">{kb.stats?.documents ?? 0} 文档</span>{choice({ kb_id: kb.id, name: kb.name })}
      </label>,
    );
  }
  return (
    <>
      <Search value={query} onChange={setQuery} placeholder="搜索知识库" />
      <div className="kbo-klist">{rows}</div>
      {error ? <div className="kbo-pnote">{error}</div> : null}
      {data && rows.length === 0 ? <div className="kbo-pnote">没有可选的知识库</div> : null}
      <div className="kbo-pickfoot">
        <span>{selected.length >= 50 ? '最多选择 50 项' : `已选 ${selected.length} 项`}</span>
        <button type="button" disabled={saving} onClick={close}>取消</button>
        <button type="button" className="kbo-pickconfirm" disabled={saving} onClick={() => void save()}>{saving ? '保存中…' : '确定'}</button>
      </div>
    </>
  );
}

function packageMeta(pkg: PackageItem): string {
  if (pkg.status === 'building') return '构建中';
  if (pkg.status === 'draft' && !pkg.current_version) return '草稿';
  return `${pkg.counts?.objects ?? 0} 对象 · ${pkg.counts?.operations ?? 0} 操作`;
}

function PkgPop({ handle, agent, close }: { handle: ContextHandle; agent: AgentInfo; close(): void }) {
  const forModel = agent.key === 'model';
  const [query, setQuery] = useState('');
  const [chosen, setChosen] = useState<Record<string, string>>({});
  const [versionsOf, setVersionsOf] = useState<{ pkg: PackageItem; top: number } | null>(null);
  const { data, error } = useLoad(async () => itemsOf<PackageItem>(await ask('hub', 'GET', '/v1/packages')), []);
  const current = handle.ctx.package;
  const versionOf = (pkg: PackageItem) => chosen[pkg.id]
    ?? (current?.id === pkg.id ? current.version : pkg.current_version || pkg.latest_version || '');
  // the consumer answers from a published version; a draft (a build that has not published yet) is only for modeling
  const usable = (pkg: PackageItem) => forModel || Boolean(pkg.current_version);
  const pick = (pkg: PackageItem, version = versionOf(pkg)) => {
    if (!usable(pkg)) return;
    const ref: PackageRef = { id: pkg.id, name: pkg.name, version, mode: forModel ? 'base' : 'locked' };
    void handle.update({ package: ref });
    close();
  };
  const list = (data || [])
    .filter(usable)
    .filter((pkg) => !query.trim() || pkg.name.toLowerCase().includes(query.trim().toLowerCase()));
  return (
    <>
      <Search value={query} onChange={setQuery} placeholder="搜索本体包" />
      {list.map((pkg) => {
        const version = versionOf(pkg);
        return (
          <div key={pkg.id} className="kbo-pr" onClick={() => pick(pkg)}>
            <Tile id={pkg.id} name={pkg.name} />
            <div className="kbo-tx"><b>{pkg.name}</b><i>{packageMeta(pkg)}</i></div>
            {version && usable(pkg) ? (
              <span className="kbo-vs" onClick={(event) => {
                event.stopPropagation();
                const row = event.currentTarget.parentElement as HTMLElement;
                setVersionsOf(versionsOf?.pkg.id === pkg.id ? null : { pkg, top: row.offsetTop });
              }}>v{version}<Icon name="down" /></span>
            ) : null}
            <span style={{ width: 16 }} />
          </div>
        );
      })}
      {error ? <div className="kbo-pnote">{error}</div> : null}
      <div className="kbo-sep" />
      <div className="kbo-pf" onClick={() => { close(); openPackagePage(); }}>
        <Icon name="cube" />管理本体包<span className="kbo-pfo"><Icon name="out" /></span>
      </div>
      {versionsOf ? (
        <VersionPop pkg={versionsOf.pkg} top={versionsOf.top} selected={versionOf(versionsOf.pkg)}
          onPick={(version) => {
            setChosen({ ...chosen, [versionsOf.pkg.id]: version });
            setVersionsOf(null);
            pick(versionsOf.pkg, version);
          }} />
      ) : null}
    </>
  );
}

function VersionPop({ pkg, top, selected, onPick }: { pkg: PackageItem; top: number; selected: string; onPick(v: string): void }) {
  const { data } = useLoad(async () => itemsOf<VersionItem>(await ask('hub', 'GET', `/v1/packages/${seg(pkg.id)}/versions`)), [pkg.id]);
  return (
    <div className="kbo-pop kbo-verpop" style={{ top: top + 4 }} onClick={(event) => event.stopPropagation()}>
      {(data || []).map((item) => (
        <div key={item.version} className={`kbo-pr kbo-ver${item.version === selected ? ' kbo-on' : ''}`} onClick={() => onPick(item.version)}>
          v{item.version}{item.is_current || item.version === pkg.current_version ? <span className="kbo-cur">当前</span> : null}
        </div>
      ))}
    </div>
  );
}

const POP_WIDTH: Record<Pop, number> = { kb: 340, pkg: 372 };

function Popover({ kind, anchor, handle, agent, close }: { kind: Pop; anchor: RefObject<HTMLElement>; handle: ContextHandle;
  agent: AgentInfo; close(): void }) {
  const ref = useRef<HTMLDivElement>(null);
  const style = usePlacement(anchor, ref, kind);
  useEffect(() => {
    const onDown = (event: MouseEvent) => {
      const target = event.target as Node;
      if (ref.current?.contains(target) || anchor.current?.contains(target)) return;
      close();
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') close();
    };
    document.addEventListener('mousedown', onDown);
    window.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      window.removeEventListener('keydown', onKey);
    };
  }, [anchor, close]);
  return createPortal(
    <div className="kbo-root kbo-popwrap">
      <div className="kbo-pop" ref={ref} style={{ ...style, width: POP_WIDTH[kind] }}>
        {kind === 'kb' ? <KbPop handle={handle} close={close} /> : null}
        {kind === 'pkg' ? <PkgPop handle={handle} agent={agent} close={close} /> : null}
      </div>
    </div>,
    document.body,
  );
}

// ---- the toolbar -------------------------------------------------------------------------------------------

function ToolButton({ open, icon, label, onClick, anchor }: { open: boolean; icon: 'book' | 'cube'; label: string;
  onClick(): void; anchor: RefObject<HTMLSpanElement> }) {
  return (
    <span ref={anchor} className={`kbo-tb${open ? ' kbo-open' : ''}`} role="button" onClick={onClick}>
      <Icon name={icon} />{label}<Chevron />
    </span>
  );
}

function OntologyToolbar({ agent, sessionId }: ToolbarProps & { agent: AgentInfo }) {
  const handle = useSessionContext(sessionId, agent);
  useEffect(() => {
    // a start chosen on the 本体包 page («提问», «构建», «请建模补出处»): its package as if picked from the list,
    // its text in the composer
    if (sessionId) return undefined;
    const apply = () => void applyPendingStart(agent, handle.update);
    apply();
    window.addEventListener(PENDING_EVENT, apply);
    return () => window.removeEventListener(PENDING_EVENT, apply);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [agent.key, sessionId]);
  const chipsOutlet = useChipOutletMounted();
  const [pop, setPop] = useState<Pop | null>(null);
  const anchors = { kb: useRef<HTMLSpanElement>(null), pkg: useRef<HTMLSpanElement>(null) };
  const close = useMemo(() => () => setPop(null), []);
  const toggle = (kind: Pop) => setPop((current) => (current === kind ? null : kind));
  return (
    <span className="kbo-root kbo-toolbar">
      <ToolButton open={pop === 'kb'} icon="book" label="知识库" onClick={() => toggle('kb')} anchor={anchors.kb} />
      {picksPackage(agent) ? (
        <ToolButton open={pop === 'pkg'} icon="cube" label="本体包" onClick={() => toggle('pkg')} anchor={anchors.pkg} />
      ) : null}
      {chipsOutlet ? null : <Chips handle={handle} />}
      {pop ? <Popover kind={pop} anchor={anchors[pop]} handle={handle} agent={agent} close={close} /> : null}
    </span>
  );
}

export function TaskInputToolbar(props: ToolbarProps) {
  const agent = agentOf(props.agentTemplateName);
  if (!agent) return null;
  return <OntologyToolbar agent={agent} {...props} />;
}

/** Swarm's mode, permission and project-folder controls make no sense for the two ontology agents; DeepAnalyze
 * works in its own remote workspace, so a project folder would only say where its files are downloaded to. */
export function hideFor(ctx: { agentTemplateName?: string }): { mode?: boolean; permission?: boolean; projectDir?: boolean } {
  const agent = agentOf(ctx.agentTemplateName);
  if (isOntologyAgent(agent)) return { mode: true, permission: true, projectDir: true };
  return agent?.key === 'da' ? { projectDir: true } : {};
}

export type { SessionContext };
