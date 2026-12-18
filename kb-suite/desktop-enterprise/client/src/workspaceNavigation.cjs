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

module.exports = { loadWorkspace };
