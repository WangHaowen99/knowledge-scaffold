// Knowledge-only picks live in kb-gateway; modeling/consumer package contexts stay in onto-hub.
// Before a conversation exists the choice is a draft per agent in the page; it is stored
// when the host creates the conversation for its first message (applicationPluginBeforeFirstMessage).
import { useEffect, useSyncExternalStore } from 'react';
import { ApiError, call, seg } from '../api';
import type { Reply } from '../api';
import { activeSessionId, fillComposer, openPackagePage, pluginRequest } from '../hostAdapter';
import type { PackageTarget } from '../hostAdapter';
import { AGENTS, agentOf } from '../agents';
import type { AgentInfo } from '../agents';

export interface KbRef {
  kb_id: string;
  name: string;
  folder?: { path: string; name: string; documents?: number };
}

export interface PackageRef {
  id: string;
  name: string;
  version: string;
  mode: 'base' | 'locked';
}

export interface ConnectorRef {
  id: string;
  name: string;
}

export interface SessionContext {
  agent: 'modeling' | 'consumer' | null;
  kbs: KbRef[];
  package: PackageRef | null;
  connectors: ConnectorRef[];
  locked?: boolean;
}

interface Slot {
  ctx: SessionContext;
  error: string | null;
  loaded: boolean;
  loading?: Promise<void>;
}

const EMPTY: SessionContext = { agent: null, kbs: [], package: null, connectors: [] };
const slots = new Map<string, Slot>();
const listeners = new Set<() => void>();

function changed(): void {
  for (const listener of listeners) listener();
}

function keyOf(sessionId: string | undefined, agent: AgentInfo): string {
  return sessionId ? `s:${agent.contextAgent ? 'hub' : 'knowledge'}:${sessionId}` : `new:${agent.key}`;
}

function slot(key: string): Slot {
  let found = slots.get(key);
  if (!found) {
    found = { ctx: EMPTY, error: null, loaded: key.startsWith('new:') };
    slots.set(key, found);
  }
  return found;
}

function set(key: string, patch: Partial<Slot>): void {
  slots.set(key, { ...slot(key), ...patch });
  changed();
}

function normalise(body: unknown): SessionContext {
  const raw = (body && typeof body === 'object' ? body : {}) as Partial<SessionContext>;
  return {
    agent: raw.agent ?? null, kbs: raw.kbs || [], package: raw.package || null, connectors: raw.connectors || [],
    locked: Boolean(raw.locked),
  };
}

function request(sessionId: string, agent: AgentInfo, method: 'GET' | 'PUT', ctx?: SessionContext): Promise<Reply<SessionContext>> {
  if (agent.contextAgent) {
    return call<SessionContext>('hub', method, `/v1/sessions/${seg(sessionId)}/context`, ctx ? { body: body(ctx) } : {});
  }
  return pluginRequest<Reply<SessionContext>>('plugin.kb_onto.knowledge_context', {
    session_id: sessionId, method, ...(ctx ? { body: { kbs: ctx.kbs } } : {}),
  });
}

/** Read the context owned by this agent's service; caches are separate across the two services. */
export async function loadContext(sessionId: string, agent: AgentInfo, force = false): Promise<void> {
  const key = keyOf(sessionId, agent);
  const found = slot(key);
  if ((found.loaded && !force) || found.loading) return found.loading;
  const loading = request(sessionId, agent, 'GET')
    .then((reply) => {
      if (reply.status === 404) set(key, { ctx: EMPTY, loaded: true, error: null });
      else if (reply.status < 400) set(key, { ctx: normalise(reply.body), loaded: true, error: null });
      else set(key, { loaded: true, error: (reply.body as { error?: { message?: string } })?.error?.message || '读取会话设置失败' });
    })
    .catch((err: unknown) => set(key, { loaded: true, error: err instanceof Error ? err.message : String(err) }))
    .finally(() => {
      slot(key).loading = undefined;
    });
  slots.set(key, { ...found, loading });
  return loading;
}

function body(ctx: SessionContext): Record<string, unknown> {
  return { agent: ctx.agent, kbs: ctx.kbs, package: ctx.package, connectors: ctx.connectors };
}

/** A refused change rolls back to `before` and leaves its error. */
async function store(sessionId: string, agent: AgentInfo, next: SessionContext, before: SessionContext): Promise<void> {
  const key = keyOf(sessionId, agent);
  set(key, { ctx: next, loaded: true, error: null });
  try {
    const reply = await request(sessionId, agent, 'PUT', next);
    if (reply.status >= 400) {
      const message = (reply.body as { error?: { message?: string } })?.error?.message;
      throw new ApiError('conflict', reply.status === 409 ? '会话已经开始，本体包不能再换' : message || '保存失败', reply.status);
    }
    if (reply.body && typeof reply.body === 'object') set(key, { ctx: normalise(reply.body) });
  } catch (err) {
    set(key, { ctx: before, error: err instanceof Error ? err.message : String(err) });
  }
}

/**
 * Apply a change. Before the conversation exists it stays a draft in the page (choosing does not open a
 * conversation); the draft is saved when the conversation is created for its first message
 * (`beforeFirstMessage`). Resolves with the session it went to, or null for a draft.
 */
export async function update(sessionId: string | undefined, agent: AgentInfo,
  patch: Partial<SessionContext>): Promise<string | null> {
  const key = keyOf(sessionId, agent);
  const before = slot(key).ctx;
  const next: SessionContext = { ...before, ...patch, agent: agent.contextAgent };
  if (!sessionId) {
    set(key, { ctx: next, error: null });
    return null;
  }
  await store(sessionId, agent, next, before);
  return sessionId;
}

/**
 * The host created a conversation from the composer and is about to send its first message: the draft picked for
 * that agent is saved under the new session first, so the agent reads it from its first turn.
 */
export async function beforeFirstMessage(ctx: { sessionId: string; agentTemplateName?: string }): Promise<void> {
  const agent = agentOf(ctx.agentTemplateName);
  if (!agent || !ctx.sessionId) return;
  const draftKey = keyOf(undefined, agent);
  const draft = slots.get(draftKey);
  if (!draft || (draft.ctx.kbs.length === 0 && !draft.ctx.package)) return;
  slots.delete(draftKey);
  await store(ctx.sessionId, agent, { ...draft.ctx, agent: agent.contextAgent }, EMPTY);
}

export interface ContextHandle {
  ctx: SessionContext;
  error: string | null;
  update(patch: Partial<SessionContext>): Promise<string | null>;
}

export function useSessionContext(sessionId: string | undefined, agent: AgentInfo): ContextHandle {
  const key = keyOf(sessionId, agent);
  const current = useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => slot(key),
  );
  useEffect(() => {
    if (!sessionId) return undefined;
    void loadContext(sessionId, agent);
    const reload = () => void loadContext(sessionId, agent, true);
    window.addEventListener('kb-onto:context-changed', reload);
    return () => window.removeEventListener('kb-onto:context-changed', reload);
  }, [sessionId, agent]);
  return { ctx: current.ctx, error: current.error, update: (patch) => update(sessionId, agent, patch) };
}

/** The package page at the package the open conversation uses; `target` fills in or overrides the rest. */
export async function openPackageOfActiveSession(target: PackageTarget = { tab: 'ds' }): Promise<void> {
  const sid = activeSessionId();
  if (sid) await loadContext(sid, AGENTS.consume);
  const pkg = sid ? slot(keyOf(sid, AGENTS.consume)).ctx.package : null;
  const given = Object.fromEntries(Object.entries(target).filter(([, value]) => value !== undefined)) as PackageTarget;
  openPackagePage(pkg ? { package_id: pkg.id, version: pkg.version, ...given } : given);
}

// ---- a start chosen elsewhere (the 本体包 page's 「提问」「继续构建」「请建模补出处」) -------------------------------

export interface PendingPackage {
  id: string;
  name?: string;
  version?: string | null;
}

/** What the next new conversation with an agent starts with: a package, knowledge bases, and text for the composer. */
export interface PendingStart {
  package?: PendingPackage;
  kbs?: KbRef[];
  prompt?: string;
}

const pending = new Map<string, PendingStart>();

export const PENDING_EVENT = 'kb-onto:pending-package';

export function setPendingStart(agentKey: string, start: PendingStart): void {
  pending.set(agentKey, start);
  window.dispatchEvent(new CustomEvent(PENDING_EVENT));
}

export function takePendingStart(agentKey: string): PendingStart | null {
  const found = pending.get(agentKey) ?? null;
  pending.delete(agentKey);
  return found;
}

/** A pending package as the context stores it: its name and a version (the current one when none was given). */
export async function resolvePending(pkg: PendingPackage, agent: AgentInfo): Promise<PackageRef> {
  let { name, version } = pkg;
  if (!name || !version) {
    const reply = await call<{ name?: string; current_version?: string | null; latest_version?: string | null }>(
      'hub', 'GET', `/v1/packages/${seg(pkg.id)}`);
    const body = reply.status < 400 ? reply.body : {};
    name ||= body.name || pkg.id;
    version ||= body.current_version || body.latest_version || '';
  }
  return { id: pkg.id, name, version: version || '', mode: agent.key === 'model' ? 'base' : 'locked' };
}

/**
 * Carry out a pending start for the new conversation: the package and knowledge bases are chosen as if picked from
 * the lists, in one change, then the text goes into the composer for the user to read and send (a build is long
 * enough to deserve a look first). A package that cannot be looked up is left out; the rest still goes.
 */
export async function applyPendingStart(agent: AgentInfo, update: ContextHandle['update']): Promise<boolean> {
  const start = takePendingStart(agent.key);
  if (!start) return false;
  const patch: Partial<SessionContext> = {};
  if (start.package) {
    try {
      patch.package = await resolvePending(start.package, agent);
    } catch {
      // chosen by hand then
    }
  }
  if (start.kbs?.length) patch.kbs = start.kbs;
  let sessionId: string | null = null;
  if (Object.keys(patch).length) {
    try {
      sessionId = await update(patch);
    } catch {
      sessionId = activeSessionId();
    }
  }
  if (start.prompt) fillComposer(sessionId, start.prompt);
  return true;
}

/** Test seam: what a session (or, without one, an agent's draft) holds. */
export function peekContext(sessionId: string | undefined, agent: AgentInfo): SessionContext {
  return slot(keyOf(sessionId, agent)).ctx;
}

/** Test seam. */
export function resetContexts(): void {
  slots.clear();
  pending.clear();
}
