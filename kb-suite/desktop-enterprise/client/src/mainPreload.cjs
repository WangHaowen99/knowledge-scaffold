'use strict';

/**
 * Main Window Preload for WorkSwarm Enterprise Desktop (Middleware A).
 *
 * Exposes `window.pywebview.api` (for native Windows/macOS directory & file
 * pickers) WITHOUT setting `window.jiuwenDesktop`, so WorkSwarm's frontend does
 * not assume the full internal Playwright/browser-panel Electron bridge exists
 * (which otherwise calls `window.jiuwenDesktop.browser.onPanelsChanged(...)`).
 */

const { contextBridge, ipcRenderer } = require('electron');

const selectDirectory = () => ipcRenderer.invoke('ent:select-project-directory');
const selectLocalFile = (initialPath, title) =>
  ipcRenderer.invoke('ent:select-local-file', { initialPath, title });

contextBridge.exposeInMainWorld('pywebview', {
  api: {
    select_project_directory: selectDirectory,
    select_local_file_path: selectLocalFile,
  },
});

contextBridge.exposeInMainWorld('workswarmEnterpriseDesktop', {
  isEnterpriseDesktop: true,
  selectProjectDirectory: selectDirectory,
  selectLocalFilePath: selectLocalFile,
  getSidecarStatus: () => ipcRenderer.invoke('ent:get-state'),
  ...(location.protocol === 'file:' ? {
    getLoginServer: () => ipcRenderer.invoke('ent:get-login-server'),
    loginWithKey: (key) => ipcRenderer.invoke('ent:login-with-key', key),
    loginWithPassword: (credentials) => ipcRenderer.invoke('ent:login-with-password', credentials),
  } : {}),
});
