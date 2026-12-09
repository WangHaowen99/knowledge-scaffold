function detailKey(run) {
  return JSON.stringify([
    run.state, run.current?.slice_id, run.current?.step_label, run.slices?.done, run.slices?.total,
    run.decisions, run.suspended, run.needs_review, run.acknowledged,
  ]);
}

// 摘要让运行条即时更新，完整详情仅在有进展时刷新，不跟着用量心跳重复读取。
export function createAutobuildSync({ runId, fetchRun, onRun }) {
  let active = true;
  let revision = 0;
  let current = null;
  let detail = null;
  let duringFetch = null;
  let pending = null;

  function update(data) {
    if (!active) return;
    const next = { ...current, ...data };
    if (!current || detailKey(next) !== detailKey(current)) revision += 1;
    current = next;
    duringFetch = { ...duringFetch, ...data };
    onRun(current);
  }

  function refresh(invalidate = false) {
    if (!active) return Promise.resolve();
    if (invalidate) revision += 1;
    if (pending) return pending;
    pending = (async () => {
      while (active) {
        const started = revision;
        duringFetch = null;
        const result = await fetchRun();
        if (!active) return;
        if (started !== revision) continue;
        // 请求在途时到达的用量摘要可以覆盖详情里的旧用量。
        detail = result;
        current = { ...result, ...duringFetch };
        onRun(current);
        return;
      }
    })().finally(() => { pending = null; });
    return pending;
  }

  return {
    update,
    refresh,
    receive({ type, data }, drawer) {
      if (type === 'stream.reset') return refresh(true);
      if (data?.run_id !== runId) return undefined;
      if (type === 'autobuild.run.updated') {
        update(data);
        if (drawer && (!detail || detailKey(current) !== detailKey(detail))) return refresh();
      }
      if (type === 'autobuild.finished' || (type === 'autobuild.safe_point' && (drawer || data.next !== 'continue'))) {
        return refresh(true);
      }
      return undefined;
    },
    dispose() { active = false; },
  };
}
