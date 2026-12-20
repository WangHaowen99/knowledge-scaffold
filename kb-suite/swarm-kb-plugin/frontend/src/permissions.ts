import type { BackendInfo } from './backend';
import type { DocumentItem, KnowledgeBase, SearchHit } from './types';

const MANAGED_BACKENDS = new Set(['dap', 'weknora']);

export function isManagedBackend(kb: KnowledgeBase | null | undefined) {
  const backend = kb?.backend;
  return Boolean(backend && backend.type !== 'ojw-knora' && MANAGED_BACKENDS.has(backend.id));
}

// Only the gateway's ownership decision conveys kb.delete. Configuration is delegable.
export function managedOwner(kb: KnowledgeBase | null, enterprise: boolean) {
  return enterprise && isManagedBackend(kb) && kb?.access?.role === 'owner';
}

export const daOwner = managedOwner;

export function canShare(kb: KnowledgeBase, enterprise: boolean) {
  return managedOwner(kb, enterprise) && Array.isArray(kb.access?.actions);
}

export function libraryConfigSchema(backend: Pick<BackendInfo, 'id' | 'config_schema'> | undefined, enterprise: boolean) {
  if (enterprise && backend?.id !== 'weknora') return null;
  return backend?.config_schema ?? null;
}

export function canRead(kb: KnowledgeBase | null) {
  return Boolean(kb && (kb.access?.actions?.includes('read') ?? true));
}

const ownerFeatures = new Set([
  'actions', 'jobs', 'folders.delete', 'kbs.reprocess', 'documents.cancel', 'wiki.write', 'questions', 'profile',
]);

/** Apply the same limits to list and detail responses, before tree, polling, upload queue or drawers see them. */
export function libraryForPage(kb: KnowledgeBase, enterprise: boolean): KnowledgeBase {
  if (!enterprise) return kb;
  const ojw = kb.backend?.id === 'ojw' || kb.backend?.type === 'ojw-knora';
  const managed = isManagedBackend(kb);
  const actions = kb.access?.actions;
  const owner = managedOwner(kb, enterprise);
  const read = canRead(kb);
  const features = kb.features?.filter((feature) => {
    if (feature === 'settings') return false; // backend-wide, outside library configuration
    // Older gateways already filter library features when actions are absent.
    if (!ojw && (!managed || !actions)) return true;
    if (ojw && actions && !actions.includes('download') &&
        ['documents.file', 'documents.file.range', 'documents.export'].includes(feature)) return false;
    if (feature.startsWith('ingest.') || feature === 'uploads') return managed && actions?.includes('upload');
    if (feature === 'kbs.write') return managed && actions?.includes('config');
    if (!read) return false;
    if (feature === 'documents.reprocess') return managed && actions?.includes('update');
    if (feature === 'documents.delete') return managed && actions?.includes('delete');
    if (ownerFeatures.has(feature)) return owner;
    // Keep range and export capabilities for documents with an independent download grant.
    if (managed && feature === 'documents.file') return actions?.includes('download');
    return true;
  });
  return features?.length === kb.features?.length ? kb : { ...kb, features };
}

export function supportsCreate(backend: Pick<BackendInfo, 'id' | 'readonly' | 'features' | 'spaces'> & { type?: string }, enterprise: boolean) {
  if (backend.readonly || !backend.features.includes('kbs.write')) return false;
  if (enterprise && (!MANAGED_BACKENDS.has(backend.id) || backend.type === 'ojw-knora')) return false;
  return backend.spaces === undefined ? !enterprise : Boolean(backend.spaces?.length);
}

export function selectedSpace(spaces: BackendInfo['spaces'], picked: string) {
  if (spaces?.length === 1) return spaces[0].space_id;
  return spaces?.find((space) => space.space_id === picked)?.space_id;
}

/** A grant for just this document may differ from the library's file feature in either direction. */
export function canDownload(doc: Pick<DocumentItem, 'can_download'>, fallback: boolean) {
  return doc.can_download ?? fallback;
}

export function canOpenOriginal(kb: KnowledgeBase | undefined, doc: Pick<DocumentItem, 'can_download'>, fallback: boolean, enterprise: boolean) {
  if (enterprise && (kb?.backend?.id === 'ojw' || kb?.backend?.type === 'ojw-knora')) return fallback && doc.can_download !== false;
  return canDownload(doc, fallback);
}

export function accessKey(kb: KnowledgeBase | null) {
  return JSON.stringify([kb?.id, kb?.backend?.id, kb?.access?.role, kb?.access?.owner, kb?.access?.actions?.slice().sort(), kb?.features]);
}

type Grant = Pick<DocumentItem, 'id' | 'can_download'>;

export function hitSources(hit: Pick<SearchHit, 'chunk_type' | 'doc_id' | 'wiki_sources'>) {
  return hit.chunk_type === 'wiki_page' ? hit.wiki_sources ?? [] : [hit.doc_id];
}

/** Revalidate the displayed hits without resubmitting the user's query or fetching document bodies. */
export async function readableHits(
  ids: string[],
  page: (offset: number) => Promise<{ items: Grant[]; total: number }>,
  current: () => boolean,
) {
  const wanted = new Set(ids);
  const grants = new Map<string, boolean | undefined>();
  let offset = 0;
  while (wanted.size && current()) {
    const { items, total } = await page(offset);
    for (const doc of items) {
      if (wanted.delete(doc.id)) grants.set(doc.id, doc.can_download);
    }
    offset += items.length;
    if (!items.length || offset >= total) break;
  }
  return grants;
}
