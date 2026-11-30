// Loading server data into components, plus a tiny invalidation bus: events from
// the services call `invalidate('<key prefix>')` and every hook whose key starts
// with it loads again, keeping the old data on screen meanwhile.

import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import type { Api } from '../api/client.ts';
import { ApiError } from '../api/transport.ts';

export const ApiContext = createContext<Api | null>(null);

export function useApi(): Api {
  const api = useContext(ApiContext);
  if (!api) throw new Error('ApiContext missing');
  return api;
}

const listeners = new Set<(prefix: string) => void>();
export function invalidate(prefix: string): void {
  for (const l of listeners) l(prefix);
}

export type Loaded<T> = {
  data: T | undefined;
  error: ApiError | null;
  loading: boolean;
  reload: () => void;
  set: (v: T) => void;
};

// keep: show the previous key's data until the new one arrives (no blank frame between selections)
export function useLoad<T>(key: string | null, load: () => Promise<T>, opts?: { keep?: boolean }): Loaded<T> {
  const keep = opts?.keep ?? false;
  const [state, setState] = useState<{ key: string | null; data: T | undefined; error: ApiError | null; loading: boolean }>({
    key, data: undefined, error: null, loading: key !== null,
  });
  const [tick, setTick] = useState(0);
  const loadRef = useRef(load);
  loadRef.current = load;

  useEffect(() => {
    if (key === null) return undefined;
    let live = true;
    setState((s) => ({ key, data: s.key === key || keep ? s.data : undefined, error: null, loading: true }));
    loadRef.current().then(
      (data) => {
        if (live) setState({ key, data, error: null, loading: false });
      },
      (e: unknown) => {
        const err = e instanceof ApiError ? e : new ApiError('error', String((e as Error)?.message ?? e), 0);
        if (live) setState((s) => ({ key, data: s.key === key ? s.data : undefined, error: err, loading: false }));
      },
    );
    return () => {
      live = false;
    };
  }, [key, tick]);

  useEffect(() => {
    if (key === null) return undefined;
    const l = (prefix: string) => {
      if (key.startsWith(prefix)) setTick((t) => t + 1);
    };
    listeners.add(l);
    return () => {
      listeners.delete(l);
    };
  }, [key]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  const set = useCallback((v: T) => setState((s) => ({ ...s, data: v })), []);
  const same = state.key === key;
  return { data: same || keep ? state.data : undefined, error: same ? state.error : null, loading: !same || state.loading, reload, set };
}
