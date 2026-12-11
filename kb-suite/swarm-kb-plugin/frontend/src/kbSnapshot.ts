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

/** Keep a bounded set of complete snapshots within one mounted user workspace. */
export function kbSnapshotCache(limit = 12) {
  const entries = new Map<string, KbSnapshot>();
  return {
    get(id: string): KbSnapshot | undefined {
      const snapshot = entries.get(id);
      if (snapshot) {
        entries.delete(id);
        entries.set(id, snapshot);
      }
      return snapshot;
    },
    set(snapshot: KbSnapshot): void {
      entries.delete(snapshot.kb.id);
      entries.set(snapshot.kb.id, snapshot);
      while (entries.size > Math.max(1, limit)) entries.delete(entries.keys().next().value!);
    },
  };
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
  onFolders?: (folders: FolderSnapshot) => void,
): Promise<KbSnapshot> {
  const [kb, folders] = await Promise.all([readKb(), readFolders?.().then((value) => {
    onFolders?.(value);
    return value;
  })]);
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
