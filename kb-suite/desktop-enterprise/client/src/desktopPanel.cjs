'use strict';

const path = require('node:path');
const { WebContentsView, ipcMain } = require('electron');

// The panel lives above the workspace, so navigation cannot remove it mid-login.
async function createDesktopPanel(win, onChoice) {
  const view = new WebContentsView({
    webPreferences: {
      preload: path.join(__dirname, 'desktopPanelPreload.cjs'),
      contextIsolation: true, sandbox: true, nodeIntegration: false, devTools: false, spellcheck: false,
    },
  });
  const web = view.webContents;
  view.setBackgroundColor('#00000000');
  view.setVisible(false);
  win.contentView.addChildView(view);
  const fit = () => {
    const [width, height] = win.getContentSize();
    view.setBounds({ x: 0, y: 0, width, height });
  };
  fit();
  win.on('resize', fit);
  let state = null;
  function show(next) {
    if (win.isDestroyed() || web.isDestroyed()) return;
    state = next;
    win.setProgressBar(next?.kind === 'loading' ? 2 : -1);
    if (next) {
      fit();
      web.send('ent:panel', next);
      view.setVisible(true);
      web.focus();
    } else {
      view.setVisible(false);
      web.send('ent:panel', { kind: 'hidden' });
      win.webContents.focus();
    }
  }
  function action(event, value, prestart) {
    if (event.sender !== web || event.senderFrame !== web.mainFrame || state?.kind !== 'mode') return;
    if (value === 'cancel') show(null);
    else if ((value === 'enterprise' || value === 'hybrid') && typeof prestart === 'boolean') onChoice(value, prestart);
  }
  ipcMain.on('ent:panel-action', action);
  web.setWindowOpenHandler(() => ({ action: 'deny' }));
  web.on('will-navigate', (event) => event.preventDefault());
  win.once('closed', () => {
    ipcMain.removeListener('ent:panel-action', action);
    if (!web.isDestroyed()) web.close();
  });
  await web.loadFile(path.join(__dirname, 'desktopPanel.html'));
  return {
    get visible() { return state !== null; },
    choose: (config, status, retry, error) => show({
      kind: 'mode', mode: config.mode, signedIn: Boolean(config.desktopProfile),
      prestart: config.prestartLocalAgent !== false, status, error,
      retry: retry?.mode, retryPrestart: retry?.prestartLocalAgent,
    }),
    setRuntimeStatus(status) {
      if (state?.kind === 'mode' && !web.isDestroyed()) web.send('ent:runtime-status', status);
    },
    loading: (title, detail, solid = false) => show({ kind: 'loading', title, detail, solid }),
    hide: () => show(null),
    refocus: () => { if (state && !web.isDestroyed()) web.focus(); },
  };
}

module.exports = { createDesktopPanel };
