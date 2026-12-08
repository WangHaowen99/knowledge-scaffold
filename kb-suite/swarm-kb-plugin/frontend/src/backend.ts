import { createContext, useContext, useEffect, useState } from 'react';
import { rpc } from './rpc';
import type { KnowledgeBase } from './types';

export interface JsonSchema {
  type?: string | string[];
  title?: string;
  description?: string;
  default?: unknown;
  enum?: (string | number)[];
  'x-enum-labels'?: Record<string, string>;
  minimum?: number;
  maximum?: number;
  maxLength?: number;
  properties?: Record<string, JsonSchema>;
  /** write-only: read back as "******" when set, sending "******" keeps it */
  'x-secret'?: boolean;
}

export type Scope = 'kb' | 'document';

export interface ActionDecl {
  id: string;
  scope: Scope;
  label: string;
  description?: string;
  params_schema?: JsonSchema | null;
  confirm?: boolean;
  job?: boolean;
}

export interface ViewDecl {
  id: string;
  scope: Scope;
  label: string;
  media_type: 'text/markdown' | 'application/json';
  renderer?: 'timeline' | 'table' | 'kv' | 'text' | 'image_info';
  /** not a tab of its own: another format of the text tab, or more about the original under its preview */
  slot?: 'content' | 'file';
  /** with slot content: the name of the text itself in the format switch (e.g. MD) */
  base_label?: string;
  /** its tab follows the text tab instead of preceding it */
  after?: 'content';
}

export interface BackendInfo {
  id: string;
  label: string;
  type: string;
  default: boolean;
  readonly: boolean;
  healthy: boolean;
  error: string | null;
  features: string[];
  file_types: string[];
  limits: { max_upload_mb?: number; max_top_k?: number };
  config_schema: JsonSchema | null;
  // contract section 9 declarations; absent from a gateway that predates them
  actions?: ActionDecl[];
  views?: ViewDecl[];
  /** the backend's own names for the summary, text and original tabs, e.g. DA's levels */
  tab_labels?: { summary?: string; content?: string; file?: string } | null;
  /** detail tabs the backend does not show (contract 9.3): chunks, info */
  hide_tabs?: string[];
  settings_schema?: JsonSchema | null;
  search_options_schema?: JsonSchema | null;
  export_formats?: string[];
}

/** A knowledge base without gateway annotations comes straight from kb-service, which supports everything. */
export function has(kb: Pick<KnowledgeBase, 'features'> | null | undefined, feature: string): boolean {
  return !kb?.features || kb.features.includes(feature);
}

/**
 * Strict check for the optional mechanisms of contract section 9: only a backend that says so has them,
 * so kb-service reached directly (no gateway, no feature list) shows none of them.
 */
export function offers(kb: Pick<KnowledgeBase, 'features'> | null | undefined, feature: string): boolean {
  return Boolean(kb?.features?.includes(feature));
}

export function declaredActions(backend: BackendInfo | undefined, kb: KnowledgeBase | null | undefined, scope: Scope): ActionDecl[] {
  return offers(kb, 'actions') ? (backend?.actions ?? []).filter((a) => a.scope === scope) : [];
}

export function declaredViews(backend: BackendInfo | undefined, kb: KnowledgeBase | null | undefined, scope: Scope): ViewDecl[] {
  return offers(kb, 'views') ? (backend?.views ?? []).filter((v) => v.scope === scope) : [];
}

/** The knowledge base on screen, its backend's declarations, and a way to tell the jobs list something started. */
export interface KbScope {
  kb: KnowledgeBase;
  backend: BackendInfo | undefined;
  refreshJobs: () => void;
}

export const KbScopeContext = createContext<KbScope | null>(null);

export function useKbScope(): KbScope | null {
  return useContext(KbScopeContext);
}

/** kb-service's own settings shape (sections such as chunking, wiki, retrieval) and its hand-written forms. */
export function nativeConfig(kb: Pick<KnowledgeBase, 'features'> | null | undefined): boolean {
  return has(kb, 'config.meta');
}

// A list that is complete (every backend answered, so its features are known) is kept for a
// while; an incomplete or failed one is fetched again by the next component that needs it.
const FRESH_MS = 60_000;
let current: BackendInfo[] | null = null;
let fetchedAt = 0;
let pending: Promise<BackendInfo[]> | null = null;
const listeners = new Set<(items: BackendInfo[]) => void>();

/** `fresh`: ask again now (a saved setting changed what a backend takes), not the copy kept for a while. */
export function loadBackends(fresh = false): Promise<BackendInfo[]> {
  const complete = current !== null && current.length > 0 && current.every((b) => b.healthy);
  if (!fresh && complete && Date.now() - fetchedAt < FRESH_MS) return Promise.resolve(current as BackendInfo[]);
  if (!pending || fresh) {
    const request = rpc
      .call<{ items: BackendInfo[] }>('backends.list')
      .then((res) => {
        if (pending === request) {
          current = res.items;
          fetchedAt = Date.now();
          listeners.forEach((fn) => fn(res.items));
        }
        return res.items;
      })
      .finally(() => {
        if (pending === request) pending = null;
      });
    pending = request;
  }
  return pending;
}

export function useBackends(): BackendInfo[] | null {
  const [backends, setBackends] = useState<BackendInfo[] | null>(current);
  useEffect(() => {
    let alive = true;
    listeners.add(setBackends);
    // a plugin talking to kb-service directly has no backend list: treat it as a single native backend
    loadBackends().catch(() => alive && setBackends((cur) => cur ?? []));
    return () => {
      alive = false;
      listeners.delete(setBackends);
    };
  }, []);
  return backends;
}
