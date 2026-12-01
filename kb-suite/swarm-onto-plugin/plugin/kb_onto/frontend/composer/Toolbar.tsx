// Under the composer of the modeling and consumer agents: 「知识库」「本体包」 (and 「数据源」 for the consumer) with
// their pickers, and the chosen items as chips above the input. As in the design prototype (task.js barHtml,
// popHtml, chipsHtml).
import { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import type { CSSProperties, ReactNode, RefObject } from 'react';
import { createPortal } from 'react-dom';
import { ask, seg } from '../api';
import { agentOf, isOntologyAgent } from '../agents';
import type { AgentInfo } from '../agents';
import { openPackagePage } from '../hostAdapter';
import { Chevron, Icon, Tile } from '../ui/icons';
import { PENDING_EVENT, resolvePending, takePendingPackage, useSessionContext } from './context';
import type { ConnectorRef, ContextHandle, KbRef, PackageRef, SessionContext } from './context';

type Pop = 'kb' | 'pkg' | 'ds';

export interface ToolbarProps {
  sessionId?: string;
  agentTemplateName?: string;
  ensureSession(): Promise<string | null>;
}

/** The chips outlet gets no ensureSession: chips exist only once a choice has made the session. */
export interface ChipsProps {
  sessionId?: string;
  agentTemplateName?: string;
  ensureSession?(): Promise<string | null>;
}

const noSession = async (): Promise<string | null> => null;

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

function DbTile() {
  return <span className="kbo-kt kbo-kt-ds"><Icon name="db" size={12} /></span>;
}

export function Chips({ handle }: { handle: ContextHandle }) {
  const { ctx } = handle;
  const chips: Array<{ key: string; body: ReactNode; remove?: () => void }> = [];
  for (const kb of ctx.kbs) {
    chips.push({
      key: `kb:${kb.kb_id}:${kb.folder?.path || ''}`,
      body: <><Tile id={kb.kb_id} name={kb.name} />{kb.name}{kb.folder ? <span className="kbo-k">/ {kb.folder.name}</span> : null}</>,
      remove: () => void handle.update({ kbs: ctx.kbs.filter((item) => item !== kb) }),
    });
  }
  if (ctx.package) {
    const pkg = ctx.package;
    chips.push({
      key: `pkg:${pkg.id}`,
      body: <><Tile id={pkg.id} name={pkg.name} />{pkg.mode === 'base' ? <span className="kbo-k">基于 </span> : null}{pkg.name}
        {pkg.version ? <span className="kbo-v">v{pkg.version}</span> : null}</>,
      remove: ctx.locked ? undefined : () => void handle.update({ package: null }),
    });
  }
  for (const connector of ctx.connectors) {
    chips.push({
      key: `ds:${connector.id}`,
      body: <><DbTile />{connector.name}</>,
      remove: () => void handle.update({ connectors: ctx.connectors.filter((item) => item !== connector) }),
    });
  }
  if (chips.length === 0 && !handle.error) return null;
  return (
    <div className="kbo-chips">
      {chips.map((chip) => (
        <span className="kbo-cchip" key={chip.key}>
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
  if (!agent || !isOntologyAgent(agent)) return null;
  return <ChipsFor agent={agent} {...props} />;
}

function ChipsFor({ agent, sessionId, ensureSession }: ChipsProps & { agent: AgentInfo }) {
  const handle = useSessionContext(sessionId, agent, ensureSession ?? noSession);
  return <div className="kbo-root"><Chips handle={handle} /></div>;
}

// ---- data for the pickers -----------------------------------------------------------------------------------

interface KbItem {
  id: string;
  name: string;
  stats?: { documents?: number };
  folders?: Array<{ path: string; documents?: number }>;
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

interface ConnectorItem {
  id: string;
  name: string;
  type?: string;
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
  const kbs = itemsOf<KbItem>(await ask('kb', 'GET', '/v1/kbs'));
  const withFolders = await Promise.all(kbs.slice(0, 20).map(async (kb) => {
    try {
      const folders = itemsOf<{ path: string; documents?: number }>(await ask('kb', 'GET', `/v1/kbs/${seg(kb.id)}/folders`));
      return { ...kb, folders: folders.filter((folder) => !folder.path.includes('/')).slice(0, 12) };
    } catch {
      return kb; // a backend without folders
    }
  }));
  return [...withFolders, ...kbs.slice(20)];
}

// ---- popovers ---------------------------------------------------------------------------------------------

const COMPOSER = '[data-testid="chat-panel-compose"], .chat-input-frame, .chat-compose';
// the design opens a picker 144 px below the composer's top edge (clear of a composer without chips by 38 px),
// never over the composer itself, and a little left of its button
const POP_FROM_TOP = 144;
const POP_CLEAR = 2;
const POP_SHIFT: Record<Pop, number> = { kb: -9, pkg: -31.5, ds: -9 };

/** Fixed position under the composer, or over it when the page has no room below. */
function usePlacement(anchor: RefObject<HTMLElement>, pop: RefObject<HTMLElement>, kind: Pop): CSSProperties {
  const [style, setStyle] = useState<CSSProperties>({ visibility: 'hidden' });
  useLayoutEffect(() => {
    if (!anchor.current || !pop.current) return;
    const button = anchor.current.getBoundingClientRect();
    const frame = anchor.current.closest(COMPOSER)?.getBoundingClientRect() ?? button;
    const height = pop.current.offsetHeight;
    const below = Math.max(frame.top + POP_FROM_TOP, frame.bottom + POP_CLEAR);
    const top = below + height <= window.innerHeight - 8 ? below : Math.max(8, frame.top - 8 - height);
    setStyle({ left: Math.max(8, button.left + POP_SHIFT[kind]), top });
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
  const { data, error } = useLoad(loadKbs, []);
  const pick = (kb: KbItem, folder?: { path: string; documents?: number }) => {
    const ref: KbRef = { kb_id: kb.id, name: kb.name };
    if (folder) ref.folder = { path: folder.path, name: folder.path.split('/').pop() || folder.path, documents: folder.documents };
    void handle.update({ kbs: [ref] });
    close();
  };
  const q = query.trim().toLowerCase();
  const rows: ReactNode[] = [];
  for (const kb of data || []) {
    const folders = (kb.folders || []).filter((folder) => !q || folder.path.toLowerCase().includes(q));
    if (q && !kb.name.toLowerCase().includes(q) && folders.length === 0) continue;
    rows.push(
      <div className="kbo-kr" key={kb.id} onClick={() => pick(kb)}>
        <Tile id={kb.id} name={kb.name} />{kb.name}<span className="kbo-cnt2">{kb.stats?.documents ?? 0} 文档</span>
      </div>,
    );
    for (const folder of folders) {
      rows.push(
        <div className="kbo-kr kbo-sub" key={`${kb.id}/${folder.path}`} onClick={() => pick(kb, folder)}>
          <span className="kbo-fo"><Icon name="folder" /></span>{folder.path}<span className="kbo-cnt2">{folder.documents ?? ''}</span>
        </div>,
      );
    }
  }
  return (
    <>
      <Search value={query} onChange={setQuery} placeholder="搜索知识库或文件夹" />
      {rows}
      {error ? <div className="kbo-pnote">{error}</div> : null}
      {data && rows.length === 0 ? <div className="kbo-pnote">没有可选的知识库</div> : null}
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

const CONNECTOR_TYPES: Record<string, string> = { postgresql: 'PostgreSQL', mysql: 'MySQL', sqlserver: 'SQL Server', neo4j: 'Neo4j' };

function DsPop({ handle, close }: { handle: ContextHandle; close(): void }) {
  const [query, setQuery] = useState('');
  const { data, error } = useLoad(async () => itemsOf<ConnectorItem>(await ask('data', 'GET', '/v1/connectors')), []);
  const pick = (item: ConnectorItem) => {
    const ref: ConnectorRef = { id: item.id, name: item.name };
    void handle.update({ connectors: [ref] });
    close();
  };
  const list = (data || []).filter((item) => !query.trim() || item.name.toLowerCase().includes(query.trim().toLowerCase()));
  return (
    <>
      <Search value={query} onChange={setQuery} placeholder="搜索数据源" />
      {list.map((item) => (
        <div key={item.id} className="kbo-kr" onClick={() => pick(item)}>
          <DbTile />{item.name}<span className="kbo-cnt2">{CONNECTOR_TYPES[item.type || ''] || item.type}</span>
        </div>
      ))}
      {error ? <div className="kbo-pnote">{error}</div> : null}
      {data && list.length === 0 ? <div className="kbo-pnote">还没有数据源</div> : null}
    </>
  );
}

const POP_WIDTH: Record<Pop, number> = { kb: 340, pkg: 372, ds: 340 };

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
        {kind === 'ds' ? <DsPop handle={handle} close={close} /> : null}
      </div>
    </div>,
    document.body,
  );
}

// ---- the toolbar -------------------------------------------------------------------------------------------

function ToolButton({ open, icon, label, onClick, anchor }: { open: boolean; icon: 'book' | 'cube' | 'db'; label: string;
  onClick(): void; anchor: RefObject<HTMLSpanElement> }) {
  return (
    <span ref={anchor} className={`kbo-tb${open ? ' kbo-open' : ''}`} role="button" onClick={onClick}>
      <Icon name={icon} />{label}<Chevron />
    </span>
  );
}

function OntologyToolbar({ agent, sessionId, ensureSession }: ToolbarProps & { agent: AgentInfo }) {
  const handle = useSessionContext(sessionId, agent, ensureSession);
  useEffect(() => {
    // a package chosen on the 本体包 page («提问», «构建») is chosen here, as if picked from the list
    if (sessionId) return undefined;
    const apply = () => {
      const pkg = takePendingPackage(agent.key);
      if (pkg) void resolvePending(pkg, agent).then((ref) => handle.update({ package: ref }));
    };
    apply();
    window.addEventListener(PENDING_EVENT, apply);
    return () => window.removeEventListener(PENDING_EVENT, apply);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [agent.key, sessionId]);
  const chipsOutlet = useChipOutletMounted();
  const [pop, setPop] = useState<Pop | null>(null);
  const anchors = { kb: useRef<HTMLSpanElement>(null), pkg: useRef<HTMLSpanElement>(null), ds: useRef<HTMLSpanElement>(null) };
  const close = useMemo(() => () => setPop(null), []);
  const toggle = (kind: Pop) => setPop((current) => (current === kind ? null : kind));
  return (
    <span className="kbo-root kbo-toolbar">
      <ToolButton open={pop === 'kb'} icon="book" label="知识库" onClick={() => toggle('kb')} anchor={anchors.kb} />
      <ToolButton open={pop === 'pkg'} icon="cube" label="本体包" onClick={() => toggle('pkg')} anchor={anchors.pkg} />
      {agent.key === 'consume' ? (
        <ToolButton open={pop === 'ds'} icon="db" label="数据源" onClick={() => toggle('ds')} anchor={anchors.ds} />
      ) : null}
      {chipsOutlet ? null : <Chips handle={handle} />}
      {pop ? <Popover kind={pop} anchor={anchors[pop]} handle={handle} agent={agent} close={close} /> : null}
    </span>
  );
}

export function TaskInputToolbar(props: ToolbarProps) {
  const agent = agentOf(props.agentTemplateName);
  if (!agent || !isOntologyAgent(agent)) return null;
  return <OntologyToolbar agent={agent} {...props} />;
}

/** Swarm's mode, permission and project-folder controls make no sense for the two ontology agents. */
export function hideFor(ctx: { agentTemplateName?: string }): { mode?: boolean; permission?: boolean; projectDir?: boolean } {
  return isOntologyAgent(agentOf(ctx.agentTemplateName)) ? { mode: true, permission: true, projectDir: true } : {};
}

export type { SessionContext };
