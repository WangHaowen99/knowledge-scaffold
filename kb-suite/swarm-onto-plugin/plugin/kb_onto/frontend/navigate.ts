// Page switches asked by this plugin's frames (the 本体包 page and the 数据源 tab). Swarm keeps its navigation in
// React state, so a frame posts {type: 'kb-onto:navigate', id, target} to the page and this side switches and
// answers {type: 'kb-onto:navigate:ack', id}; without an answer the frame falls back on its own.
import { AGENTS, agentOf } from './agents';
import type { AgentKey } from './agents';
import { fromPluginFrame, openConnectorTab, openKbPage, openPackageRoute, startWithAgent } from './hostAdapter';
import { setPendingStart } from './composer/context';
import { requestConnectorRoute } from './connector/ConnectorTab';

export type NavTarget =
  | { kind: 'task'; agent: string; intent?: string; package?: { id: string; name?: string; version?: string | null }; prompt?: string }
  | { kind: 'package'; hash: string }
  | { kind: 'connector'; hash: string }
  | { kind: 'kb'; kb_id?: string; doc_id?: string; page?: number; quote?: string; title?: string };

const PACKAGE_HASH = /^#\/packages(\/|\?|$)/;
const CONNECTOR_HASH = /^#\/connectors(\/|\?|$)/;
export const CONNECTOR_TAB_KEY = 'kb-onto-datasource';
// text a frame may put in the composer; the frame is this plugin's, the cap only keeps a mistake small
const MAX_PROMPT = 2000;

/** The 知识库 page's route to a document: `#/kbs/<kb>/docs/<doc>?page=&text=` (the passage, to highlight it). */
export function kbHash(target: { kb_id?: string; doc_id?: string; page?: number; quote?: string }): string {
  if (!target.kb_id) return '';
  const query = new URLSearchParams();
  if (target.page) query.set('page', String(target.page));
  const quote = target.quote?.trim();
  if (quote) query.set('text', quote.slice(0, 200));
  const qs = query.toString();
  const doc = target.doc_id ? `/docs/${encodeURIComponent(target.doc_id)}` : '';
  return `#/kbs/${encodeURIComponent(target.kb_id)}${doc}${qs ? `?${qs}` : ''}`;
}

/** Carry out a switch; false when the target is not one this side knows. */
export function navigateTo(target: NavTarget): boolean {
  if (target.kind === 'task') {
    const agent = agentOf(target.agent);
    if (!agent || (agent.key !== 'model' && agent.key !== 'consume')) return false;
    // the new conversation first: a toolbar still showing picks the package and text up for the conversation it opens
    startWithAgent(AGENTS[agent.key].template as string);
    const prompt = typeof target.prompt === 'string' ? target.prompt.trim().slice(0, MAX_PROMPT) : '';
    const pkg = target.package?.id ? target.package : undefined;
    if (pkg || prompt) setPendingStart(agent.key as AgentKey, { package: pkg, prompt: prompt || undefined });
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
