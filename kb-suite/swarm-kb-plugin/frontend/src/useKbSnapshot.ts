import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { offers } from './backend';
import { buildTree } from './folders';
import { kbSnapshotCache, readKbSnapshot, snapshotPollDelay, snapshotRequests, type FolderSnapshot, type KbSnapshot } from './kbSnapshot';
import { accessKey, libraryForPage } from './permissions';
import { accessDenied, rpc } from './rpc';
import { errorText, useToast } from './toast';
import type { KnowledgeBase } from './types';
import { usePolling } from './usePolling';

/** One refresh and one state update for the overview, sidebar and all folder counters. */
export function useKbSnapshot(kb: KnowledgeBase | null, replaceAccess: (id: string, next: KnowledgeBase | null) => void) {
  const notify = useToast();
  const [snapshot, setSnapshot] = useState<KbSnapshot | null>(null);
  // Never share snapshots across iframe/user workspaces or persist them in browser storage.
  const cache = useRef(kbSnapshotCache());
  const pending = useRef(new Map<string, Promise<KbSnapshot>>());
  const requests = useRef(snapshotRequests());
  const kbId = kb?.id;
  const scope = rpc.enterprise ? accessKey(kb) : kbId;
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
          async () => libraryForPage(await rpc.call<KnowledgeBase>('kbs.get', { kb_id: kbId }), rpc.enterprise),
          available ? () => rpc.call<FolderSnapshot>('folders.list', { kb_id: kbId }) : undefined,
          (folders) => {
            const base = listed.current;
            // The sidebar already supplies a KB. Show its folders as soon as they arrive,
            // with the counters from that same response, while optional details finish.
            if (!rpc.enterprise && current.current === kbId && base?.id === kbId && !cache.current.get(kbId)) {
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
      if (current.current !== kbId || !requests.current.current(request)) return;
      if (rpc.enterprise && scope !== accessKey(next.kb)) replaceAccess(kbId, next.kb);
      if (!rpc.enterprise) cache.current.set(next);
      setSnapshot(next);
    } catch (err) {
      if (current.current !== kbId || !requests.current.current(request)) return;
      if (rpc.enterprise) {
        setSnapshot(null);
        if (accessDenied(err)) replaceAccess(kbId, null);
      }
      notify(errorText(err), true);
    }
  }, [kbId, available, notify, replaceAccess, scope]);
  useEffect(() => {
    if (rpc.enterprise) setSnapshot(null);
    return () => {
      requests.current.invalidate();
      if (rpc.enterprise) pending.current.clear();
    };
  }, [scope]);
  const visible = rpc.enterprise
    ? snapshot && accessKey(snapshot.kb) === scope ? snapshot : null
    : snapshot?.kb.id === kbId ? snapshot : kbId ? cache.current.get(kbId) ?? null : null;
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
