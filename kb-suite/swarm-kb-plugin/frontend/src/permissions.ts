import type { BackendInfo } from './backend';
import type { DocumentItem, KnowledgeBase, SearchHit } from './types';

// Only the gateway's ownership decision conveys kb.delete. Configuration is delegable.
export function daOwner(kb: KnowledgeBase | null, enterprise: boolean) {
  return enterprise && kb?.backend?.id === 'dap' && kb.backend.type !== 'ojw-knora' && kb.access?.role === 'owner';
}

export function canShare(kb: KnowledgeBase, enterprise: boolean) {
  return daOwner(kb, enterprise) && Array.isArray(kb.access?.actions);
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
  const da = !ojw && kb.backend?.id === 'dap';
  const actions = kb.access?.actions;
  // Older deployments have no actions and already filter features on the gateway.
  if (!ojw && (!da || !actions)) return kb;
  const owner = daOwner(kb, enterprise);
  const read = canRead(kb);
  const features = kb.features?.filter((feature) => {
    if (feature === 'settings') return false; // backend-wide, outside library configuration
    if (ojw && actions && !actions.includes('download') &&
        ['documents.file', 'documents.file.range', 'documents.export'].includes(feature)) return false;
    if (feature.startsWith('ingest.') || feature === 'uploads') return da && actions?.includes('upload');
    if (feature === 'kbs.write') return da && actions?.includes('config');
    if (!read) return false;
    if (feature === 'documents.reprocess') return da && actions?.includes('update');
    if (feature === 'documents.delete') return da && actions?.includes('delete');
    if (ownerFeatures.has(feature)) return owner;
    // Keep range and export capabilities for documents with an independent download grant.
    if (da && feature === 'documents.file') return actions?.includes('download');
    return true;
  });
  return { ...kb, features };
}

export function supportsCreate(backend: Pick<BackendInfo, 'id' | 'readonly' | 'features' | 'spaces'>, enterprise: boolean) {
  if (backend.readonly || !backend.features.includes('kbs.write')) return false;
  if (enterprise && backend.id !== 'dap') return false;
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
