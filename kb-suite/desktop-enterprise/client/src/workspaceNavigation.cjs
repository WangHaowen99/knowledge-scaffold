'use strict';

// Electron can finish loading an HTTP error document, including the offline
// page from the proxy. Only a working main page can commit a login or switch.
async function loadWorkspace(win, url, { allowOffline = false } = {}) {
  const web = win.webContents;
  const origin = new URL(url).origin;
  let status;
  const navigated = (_event, target, code) => {
    status = target.startsWith(origin + '/') ? code : undefined;
  };
  web.on('did-navigate', navigated);
  try {
    await win.loadURL(url);
    if (!allowOffline && !(status >= 200 && status < 400)) {
      throw new Error('企业工作台加载失败');
    }
  } finally {
    web.removeListener('did-navigate', navigated);
  }
}

const TICKET_PATTERN = /^[A-Za-z0-9_-]{43}$/;

// Exchange the signed-in desktop Bearer token for a one-time Hub entry ticket so
// the system browser lands on the publish panel already authenticated. When the
// enterprise server predates this endpoint or ticket exchange fails, fall back
// to the Hub's login-aware publish route without passing desktop credentials.
async function openHubPublish(web, workspaceOrigin, openExternal, { requestTicket } = {}) {
  const source = web.mainFrame;
  if (!workspaceOrigin || !source.url.startsWith(workspaceOrigin + '/')) return;
  const gallery = await web.executeJavaScriptInIsolatedWorld(1, [{
    code: `document.head.querySelector('meta[name="enterprise-gallery"]')?.content`,
  }]);
  if (web.isDestroyed() || web.mainFrame !== source || !source.url.startsWith(workspaceOrigin + '/')) return;
  const site = URL.parse(gallery);
  if (!site || !['http:', 'https:'].includes(site.protocol) || site.username || site.password ||
      site.origin === workspaceOrigin) {
    throw new Error('Invalid enterprise gallery address');
  }
  let ticket = null;
  if (typeof requestTicket === 'function') {
    try {
      const issued = await requestTicket();
      if (typeof issued === 'string' && TICKET_PATTERN.test(issued)) ticket = issued;
    } catch {
      ticket = null;
    }
    if (web.isDestroyed() || web.mainFrame !== source || !source.url.startsWith(workspaceOrigin + '/')) return;
  }
  const target = ticket
    ? new URL('/api/v1/auth/workswarm/desktop-enter?ticket=' + ticket, site.origin)
    : new URL('/profile/publish', site.origin);
  await openExternal(target.href);
}

module.exports = { loadWorkspace, openHubPublish };
