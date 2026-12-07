import type { FolderItem, KnowledgeBase, KbStats } from './types';

export interface FolderSnapshot {
  items: FolderItem[];
  /** Counts read from the same document snapshot as every folder, including root files. */
  stats?: Partial<KbStats>;
}

export interface KbSnapshot {
  kb: KnowledgeBase;
  folders: FolderItem[];
}

/** Finished knowledge bases need fewer full overview/folder reads; active work stays responsive. */
export function snapshotPollDelay(stats: Partial<KbStats> | undefined): number {
  return stats && ((stats.processing ?? 0) > 0 || (stats.queued ?? 0) > 0 || (stats.enriching ?? 0) > 0)
    ? 3000 : 15000;
}

/** Apply a complete refresh together; a folder response may supply the authoritative document counts. */
export async function readKbSnapshot(
  readKb: () => Promise<KnowledgeBase>,
  readFolders?: () => Promise<FolderSnapshot>,
): Promise<KbSnapshot> {
  const [kb, folders] = await Promise.all([readKb(), readFolders?.()]);
  return {
    kb: folders?.stats ? { ...kb, stats: { ...kb.stats, ...folders.stats } } : kb,
    folders: folders?.items ?? [],
  };
}

/** Ignore responses superseded by a new refresh or a different knowledge base. */
export function snapshotRequests() {
  let revision = 0;
  return {
    begin: () => ++revision,
    current: (request: number) => request === revision,
    invalidate: () => { revision++; },
  };
}
