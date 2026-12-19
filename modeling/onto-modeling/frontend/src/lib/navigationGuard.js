// 在发布新路由前确认离开，覆盖程序跳转、链接及浏览器历史导航。
export function createNavigationGuard() {
  const guards = new Set();
  let acceptedHash;
  return {
    register(guard) { guards.add(guard); return () => guards.delete(guard); },
    initialize(hash) { acceptedHash ??= hash; },
    accept(hash, restore) {
      if (hash === acceptedHash) return true;
      if (![...guards].every((guard) => guard())) {
        restore(acceptedHash);
        return false;
      }
      acceptedHash = hash;
      return true;
    },
  };
}
