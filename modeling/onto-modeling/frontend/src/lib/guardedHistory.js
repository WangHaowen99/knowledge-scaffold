// 给本应用的历史记录编号；取消历史导航时移动游标，不改写目标记录。
export function createGuardedHistory(browser, guard) {
  const key = '__studioHistoryIndex';
  const listeners = new Set();
  let index = browser.history.state?.[key] ?? 0;
  let hash = browser.location.hash;
  let restoring = false;
  const stamp = (value) => browser.history.replaceState({ ...browser.history.state, [key]: value }, '');
  stamp(index);
  guard.initialize(hash);
  const changed = () => {
    let target = browser.history.state?.[key];
    if (restoring) {
      if (target === index) restoring = false;
      return;
    }
    if (browser.location.hash === hash && target === index) return;
    // 普通 hash 链接新建的记录没有编号，在检查前登记位置。
    if (target == null || (target === index && browser.location.hash !== hash)) {
      target = index + 1;
      stamp(target);
    }
    if (!guard.accept(browser.location.hash, () => {
      restoring = true;
      browser.history.go(index - target);
    })) return;
    index = target;
    hash = browser.location.hash;
    for (const listener of listeners) listener(hash);
  };
  browser.addEventListener('popstate', changed);
  browser.addEventListener('hashchange', changed);
  return {
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
    navigate(nextHash) {
      if (restoring || nextHash === hash || !guard.accept(nextHash, () => {})) return;
      // pushState 不触发历史事件，主动通知订阅者。
      browser.history.pushState({ [key]: index + 1 }, '', nextHash);
      changed();
    },
  };
}
