import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { offers } from './backend';
import { buildTree } from './folders';
import { kbSnapshotCache, readKbSnapshot, snapshotPollDelay, snapshotRequests, type FolderSnapshot, type KbSnapshot } from './kbSnapshot';
import { rpc } from './rpc';
import { errorText, useToast } from './toast';
import type { KnowledgeBase } from './types';
import { usePolling } from './usePolling';

/** One refresh and one state update for the overview, sidebar and all folder counters. */
export function useKbSnapshot(kb: KnowledgeBase | null) {
  const notify = useToast();
  const [snapshot, setSnapshot] = useState<KbSnapshot | null>(null);
  // Never share snapshots across iframe/user workspaces or persist them in browser storage.
  const cache = useRef(kbSnapshotCache());
  const pending = useRef(new Map<string, Promise<KbSnapshot>>());
  const requests = useRef(snapshotRequests());
  const kbId = kb?.id;
  const current = useRef(kbId);
  current.current = kbId;
  const listed = useRef(kb);
  listed.current = kb;
  const available = offers(kb, 'folders');
  const load = useCallback(async () => {
    const request = requests.current.begin();
    if (!kbId) return;
    try {
      let read = pending.current.get(kbId);
      if (!read) {
        read = readKbSnapshot(
          () => rpc.call<KnowledgeBase>('kbs.get', { kb_id: kbId }),
          available ? () => rpc.call<FolderSnapshot>('folders.list', { kb_id: kbId }) : undefined,
          (folders) => {
            const base = listed.current;
            // The sidebar already supplies a KB. Show its folders as soon as they arrive,
            // with the counters from that same response, while optional details finish.
            if (current.current === kbId && base?.id === kbId && !cache.current.get(kbId)) {
              const first = { kb: { ...base, stats: { ...base.stats, ...folders.stats } }, folders: folders.items };
              cache.current.set(first);
              setSnapshot(first);
            }
          },
        );
        pending.current.set(kbId, read);
      }
      let next: KbSnapshot;
      try { next = await read; }
      finally { if (pending.current.get(kbId) === read) pending.current.delete(kbId); }
      cache.current.set(next);
      if (current.current === kbId && requests.current.current(request)) setSnapshot(next);
    } catch (err) {
      if (current.current === kbId && requests.current.current(request)) notify(errorText(err), true);
    }
  }, [kbId, available, notify]);
  useEffect(() => () => requests.current.invalidate(), [kbId]);
  const visible = snapshot?.kb.id === kbId ? snapshot : kbId ? cache.current.get(kbId) ?? null : null;
  const tree = useMemo(() => buildTree(visible?.folders ?? []), [visible]);
  // This stays active when the selected folder has no files and while another tab is open.
  const reload = usePolling(load, snapshotPollDelay((visible?.kb ?? kb)?.stats), Boolean(kbId));
  return {
    kb: visible?.kb ?? kb,
    items: visible?.folders ?? [],
    tree,
    reload,
    available,
    loaded: Boolean(visible),
  };
}
