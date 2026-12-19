// Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
// Use the official enterprise entry hook for unauthenticated visits and logout.
(() => {
  const entry = '/idp/v1/auth/federation/employee-entry';
  window.__JIUWEN_LOGIN_ENTRY_URL__ = entry;
  const { pathname, search } = window.location;
  if (pathname !== '/auth' && pathname !== '/auth/') {
    if (pathname === '/' && !localStorage.getItem('openjiuwen_access_token')) {
      document.documentElement.classList.add('employee-login-pending');
      window.location.replace(entry);
    }
    return;
  }
  const params = new URLSearchParams(search);
  // The existing Swarm callback exchanges its one-time code. Keep failures
  // and an explicit choice of multiple connections on the interactive page.
  if (params.has('federation_error') || params.has('federation_choices')) return;
  document.documentElement.classList.add('employee-login-pending');
  if (params.get('federation_code')) return;
  window.location.replace(localStorage.getItem('openjiuwen_access_token') ? '/' : entry);
})();
