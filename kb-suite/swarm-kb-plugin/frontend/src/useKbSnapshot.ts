import { useCallback, useEffect, useRef, useState } from 'react';
import { offers } from './backend';
import { buildTree } from './folders';
import { readKbSnapshot, snapshotRequests, type FolderSnapshot, type KbSnapshot } from './kbSnapshot';
import { rpc } from './rpc';
import { errorText, useToast } from './toast';
import type { KnowledgeBase } from './types';
import { usePolling } from './usePolling';

/** One refresh and one state update for the overview, sidebar and all folder counters. */
export function useKbSnapshot(kb: KnowledgeBase | null) {
  const notify = useToast();
  const [snapshot, setSnapshot] = useState<KbSnapshot | null>(null);
  const requests = useRef(snapshotRequests());
  const kbId = kb?.id;
  const current = useRef(kbId);
  current.current = kbId;
  const available = offers(kb, 'folders');
  const load = useCallback(async () => {
    const request = requests.current.begin();
    if (!kbId) return;
    try {
      const next = await readKbSnapshot(
        () => rpc.call<KnowledgeBase>('kbs.get', { kb_id: kbId }),
        available ? () => rpc.call<FolderSnapshot>('folders.list', { kb_id: kbId }) : undefined,
      );
      if (current.current === kbId && requests.current.current(request)) setSnapshot(next);
    } catch (err) {
      if (current.current === kbId && requests.current.current(request)) notify(errorText(err), true);
    }
  }, [kbId, available, notify]);
  useEffect(() => () => requests.current.invalidate(), [kbId]);
  // This stays active when the selected folder has no files and while another tab is open.
  usePolling(load, 3000, Boolean(kbId));
  const visible = snapshot?.kb.id === kbId ? snapshot : null;
  return {
    kb: visible?.kb ?? kb,
    items: visible?.folders ?? [],
    tree: buildTree(visible?.folders ?? []),
    reload: load,
    available,
    loaded: Boolean(visible),
  };
}
