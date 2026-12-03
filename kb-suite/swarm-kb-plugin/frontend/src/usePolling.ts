import { useEffect, useRef } from 'react';
import { startPolling } from './polling';

/** Keep progress fresh even when the current folder/filter has no running documents. */
export function usePolling(refresh: () => Promise<unknown>, delay: number, enabled = true): void {
  const interval = useRef(delay);
  interval.current = delay;
  useEffect(() => {
    if (!enabled) return;
    const polling = startPolling(refresh, () => interval.current);
    const resume = () => { if (!document.hidden) polling.refresh(); };
    window.addEventListener('focus', resume);
    document.addEventListener('visibilitychange', resume);
    return () => {
      polling.stop();
      window.removeEventListener('focus', resume);
      document.removeEventListener('visibilitychange', resume);
    };
  }, [refresh, enabled]);
}
