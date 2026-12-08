/** Poll sequentially, and stop scheduling after the view leaves. */
export function startPolling(
  refresh: () => Promise<unknown>,
  delay: () => number,
  timers = { set: (fn: () => void, ms: number) => window.setTimeout(fn, ms), clear: (id: number) => window.clearTimeout(id) },
): { refresh: () => void; stop: () => void } {
  let stopped = false;
  let running = false;
  let again = false;
  let timer: number | undefined;
  const run = async () => {
    if (stopped) return;
    if (running) { again = true; return; }
    if (timer !== undefined) timers.clear(timer);
    running = true;
    try { await refresh(); } catch { /* The caller reports request errors. */ }
    finally {
      running = false;
      if (!stopped) {
        const ms = again ? 0 : delay();
        again = false;
        timer = timers.set(() => void run(), ms);
      }
    }
  };
  void run();
  return {
    refresh: () => void run(),
    stop: () => { stopped = true; if (timer !== undefined) timers.clear(timer); },
  };
}
