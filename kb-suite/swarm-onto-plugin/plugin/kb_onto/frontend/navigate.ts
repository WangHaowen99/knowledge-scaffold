// Page switches asked by this plugin's frames (the 本体包 page and the 数据源 tab). Swarm keeps its navigation in
// React state, so a frame posts {type: 'kb-onto:navigate', id, target} to the page and this side switches and
// answers {type: 'kb-onto:navigate:ack', id}; without an answer the frame falls back on its own.
import { AGENTS, agentOf } from './agents';
import type { AgentKey } from './agents';
import { fromPluginFrame, openConnectorTab, openKbPage, openPackageRoute, startWithAgent } from './hostAdapter';
import { setPendingStart } from './composer/context';
import type { KbRef } from './composer/context';
import { requestConnectorRoute } from './connector/ConnectorTab';

export type NavTarget =
  | {
      kind: 'task'; agent: string; intent?: string; package?: { id: string; name?: string; version?: string | null }; prompt?: string;
      /** knowledge bases for the conversation (a modeling request that has to find text in the package's materials) */
      kbs?: { kb_id: string; name?: string }[];
    }
  | { kind: 'package'; hash: string }
  | { kind: 'connector'; hash: string }
  // a document by ids, or, when its material was never tied to ids, by knowledge base name, title and folder
  | KbTarget;

export type KbTarget = {
  kind: 'kb'; kb_id?: string | null; doc_id?: string | null; kb_name?: string | null; title?: string | null; folder?: string | null;
  page?: number | null; quote?: string | null;
};

const PACKAGE_HASH = /^#\/packages(\/|\?|$)/;
const CONNECTOR_HASH = /^#\/connectors(\/|\?|$)/;
export const CONNECTOR_TAB_KEY = 'kb-onto-datasource';
// what a frame may hand over (text for the composer, names, knowledge bases); the frame is this plugin's, the caps
// only keep a mistake small
const MAX_PROMPT = 2000;
const MAX_NAME = 300;
const MAX_KBS = 20;

function text(value: unknown, max = MAX_NAME): string {
  return typeof value === 'string' ? value.trim().slice(0, max) : '';
}

/**
 * The 知识库 page's route to a document (its `route.ts`): `#/kbs/<kb>/docs/<doc>?page=&text=` by ids; without a
 * document id `#/kbs/<kb>?title=&folder=…`, without a knowledge base id `#/kbs?kb_name=&title=&folder=…`; the page
 * looks names up. `text` is the passage, to highlight it. Empty when the target names no knowledge base.
 */
export function kbHash(target: Omit<KbTarget, 'kind'>): string {
  const kb = text(target.kb_id);
  const kbName = text(target.kb_name);
  if (!kb && !kbName) return '';
  const doc = text(target.doc_id);
  const title = doc ? '' : text(target.title);
  const query = new URLSearchParams();
  if (!kb) query.set('kb_name', kbName);
  if (title) {
    query.set('title', title);
    const folder = text(target.folder, 1000);
    if (folder) query.set('folder', folder);
  }
  if (doc || title) {
    const page = Number(target.page);
    if (Number.isInteger(page) && page > 0) query.set('page', String(page));
    const quote = text(target.quote, 200);
    if (quote) query.set('text', quote);
  }
  const qs = query.toString();
  const path = kb ? `/${encodeURIComponent(kb)}${doc ? `/docs/${encodeURIComponent(doc)}` : ''}` : '';
  return `#/kbs${path}${qs ? `?${qs}` : ''}`;
}

/** The knowledge bases a frame hands a new conversation: well-formed ones, each once. */
export function kbRefs(value: unknown): KbRef[] {
  if (!Array.isArray(value)) return [];
  const out: KbRef[] = [];
  for (const item of value) {
    const kbId = text((item as { kb_id?: unknown } | null)?.kb_id, 200);
    if (!kbId || out.some((kb) => kb.kb_id === kbId)) continue;
    out.push({ kb_id: kbId, name: text((item as { name?: unknown }).name, 200) || kbId });
    if (out.length === MAX_KBS) break;
  }
  return out;
}

/** Carry out a switch; false when the target is not one this side knows. */
export function navigateTo(target: NavTarget): boolean {
  if (target.kind === 'task') {
    const agent = agentOf(target.agent);
    if (!agent || (agent.key !== 'model' && agent.key !== 'consume')) return false;
    // the new conversation first: a toolbar still showing picks the package and text up for the conversation it opens
    startWithAgent(AGENTS[agent.key].template as string);
    const prompt = text(target.prompt, MAX_PROMPT);
    const pkg = target.package?.id ? target.package : undefined;
    const kbs = kbRefs(target.kbs);
    if (pkg || prompt || kbs.length) {
      setPendingStart(agent.key as AgentKey, { package: pkg, prompt: prompt || undefined, ...(kbs.length ? { kbs } : {}) });
    }
    return true;
  }
  if (target.kind === 'package' && PACKAGE_HASH.test(target.hash || '')) {
    openPackageRoute(target.hash);
    return true;
  }
  if (target.kind === 'connector' && CONNECTOR_HASH.test(target.hash || '')) {
    requestConnectorRoute(target.hash);
    openConnectorTab(CONNECTOR_TAB_KEY);
    return true;
  }
  if (target.kind === 'kb') {
    openKbPage(kbHash(target));
    return true;
  }
  return false;
}

/** Listen for this plugin's frames; returns the remover. */
export function listenForNavigation(): () => void {
  const onMessage = (event: MessageEvent) => {
    if (event.origin !== window.location.origin || !fromPluginFrame(event.source)) return;
    const data = event.data as { type?: string; id?: unknown; target?: NavTarget } | null;
    if (data?.type !== 'kb-onto:navigate' || typeof data.id !== 'string' || !data.target) return;
    if (!navigateTo(data.target)) return;
    (event.source as Window).postMessage({ type: 'kb-onto:navigate:ack', id: data.id }, window.location.origin);
  };
  window.addEventListener('message', onMessage);
  return () => window.removeEventListener('message', onMessage);
}
