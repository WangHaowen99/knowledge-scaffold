// A tiny stand-in for zustand: the hook with a selector, plus getState().
import { useSyncExternalStore } from 'react';

export function createStore<S>(initial: S) {
  let state = initial;
  const listeners = new Set<() => void>();
  const subscribe = (listener: () => void) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  };
  function useStore<T>(selector: (s: S) => T): T {
    const snapshot = () => selector(state);
    return useSyncExternalStore(subscribe, snapshot, snapshot);
  }
  useStore.getState = () => state;
  useStore.setState = (patch: Partial<S> | ((s: S) => Partial<S>)) => {
    state = { ...state, ...(typeof patch === 'function' ? patch(state) : patch) };
    for (const listener of listeners) listener();
  };
  return useStore;
}
